// An unwritten second blend source uses zero; compare the folded descriptor with a shader that explicitly writes that zero. A written output 1 is the second source through
// main0_u's dual-source specialization (dmsh_entry.py fs_uint, DMSH_TYPED_DUAL_FC), and without one counts as zero too.
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static void pixels(id<MTLRenderPipelineState> ps, __fp16 out[4]) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:4 height:4 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
    id<MTLTexture> t = [g_dev newTextureWithDescriptor:td];
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(.75, .5, .25, .875); rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLCommandQueue> q = [g_dev newCommandQueue]; id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
    [e setRenderPipelineState:ps]; [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; [e endEncoding];
    [cb commit]; [cb waitUntilCompleted]; CHECK(cb.status == MTLCommandBufferStatusCompleted, "blend draw completes");
    [t getBytes:out bytesPerRow:32 fromRegion:MTLRegionMake2D(1,1,1,1) mipmapLevel:0];
}

int main(void) { @autoreleasepool {
    mtl_init(); NSError *error = nil;
    NSString *src = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i [[vertex_id]]) { return float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0, 1); }\n"
        "fragment float4 f() { return float4(.125,.25,.5,.375); }\n"
        "struct O { float4 a [[color(0)]]; float4 b [[color(0), index(1)]]; };\n"
        "fragment O f2() { return {float4(.125,.25,.5,.375), float4(0)}; }\n"
        "struct M { float4 a [[color(0)]]; float4 b [[color(1)]]; };\n"
        "fragment M f3() { return {float4(.125,.25,.5,.375), float4(.5,.25,.125,.75)}; }\n"
        "struct M2 { float4 a [[color(0)]]; float4 c [[color(2)]]; };\n"
        "fragment M2 f4() { return {float4(.25,.25,.25,1.0), float4(1.0,0,0,0)}; }\n"
        "constant bool dm_du [[function_constant(%d)]];\n"
        "constant bool dm_not_du = !dm_du;\n"
        "struct U { float4 a [[color(0)]]; float4 b [[color(1), function_constant(dm_not_du)]]; float4 b_du [[color(0), index(1), function_constant(dm_du)]]; };\n"
        "fragment U f3_u() { U r = {}; r.a = float4(.125,.25,.5,.375); if (dm_du) r.b_du = float4(.5,.25,.125,.75); else r.b = float4(.5,.25,.125,.75); return r; }\n",
        DMSH_TYPED_DUAL_FC];
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&error];
    CHECK(lib != nil, "reference shaders compile"); if (!lib) return 1;
    NvShader *vs = [NvShader new], *fs = [NvShader new];
    vs->fn = fn4_note([lib newFunctionWithName:@"v"], lib, @"v", nil);
    fs->fn = fn4_note([lib newFunctionWithName:@"f"], lib, @"f", nil);
    fs->rf.color_known = 1; fs->rf.color_mask = 1;
    pso_key k = {0}; k.samples = 1; k.chmask = 15; k.blend_en = 1; k.cfmt[0] = MTLPixelFormatRGBA16Float;
    int factors[] = {NVN_BLEND_FUNC_SRC1_COLOR, NVN_BLEND_FUNC_ONE_MINUS_SRC1_COLOR, NVN_BLEND_FUNC_SRC1_ALPHA, NVN_BLEND_FUNC_ONE_MINUS_SRC1_ALPHA};
    for (int i = 0; i < 4; i++) {
        k.blend[0] = (blend_st){.src_rgb=factors[i], .dst_rgb=factors[(i+1)%4], .src_a=factors[(i+2)%4], .dst_a=factors[(i+3)%4], .eq_rgb=1, .eq_a=1};
        MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, nil, 0);
        int direct = blend_zero_src1(k.blend[0].src_rgb) == NVN_BLEND_FUNC_ONE && blend_zero_src1(k.blend[0].dst_rgb) == NVN_BLEND_FUNC_ZERO &&
                     blend_zero_src1(k.blend[0].src_a) == NVN_BLEND_FUNC_ONE && blend_zero_src1(k.blend[0].dst_a) == NVN_BLEND_FUNC_ZERO;
        CHECK(d.colorAttachments[0].blendingEnabled == !direct, "blending stays enabled unless folded to float ONE+ZERO direct write");
        MTLRenderPipelineDescriptor *ref = [d copy]; ref.fragmentFunction = [lib newFunctionWithName:@"f2"];
        ref.colorAttachments[0].blendingEnabled = YES;
        ref.colorAttachments[0].sourceRGBBlendFactor = bfac(k.blend[0].src_rgb); ref.colorAttachments[0].destinationRGBBlendFactor = bfac(k.blend[0].dst_rgb);
        ref.colorAttachments[0].sourceAlphaBlendFactor = bfac(k.blend[0].src_a); ref.colorAttachments[0].destinationAlphaBlendFactor = bfac(k.blend[0].dst_a);
        id<MTLRenderPipelineState> reference = [g_dev newRenderPipelineStateWithDescriptor:ref error:&error];
        CHECK(reference != nil, "explicit secondary source compiles");
        __fp16 want[4]; if (reference) pixels(reference, want);
        for (int metal4 = 0; metal4 < 2; metal4++) {
            id<MTLRenderPipelineState> ps = metal4 ? pso_build(d, 0, &error) : [g_dev newRenderPipelineStateWithDescriptor:d error:&error];
            CHECK(ps != nil, "folded pipeline compiles on both paths");
            if (ps && reference) { __fp16 got[4]; pixels(ps, got); CHECK(!memcmp(want, got, sizeof got), "folded blending equals explicit zero source"); }
        }
    }
    // Output 1 written: without dual-source support it counts as zero, as an unwritten one; with main0_u's DMSH_TYPED_DUAL_FC, the pipeline specializes it and keeps the state
    fs->fn = fn4_note([lib newFunctionWithName:@"f3"], lib, @"f3", nil); fs->rf.color_mask = 3;
    MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, nil, 0);
    CHECK(d.fragmentFunction == fs->fn && d.colorAttachments[0].sourceRGBBlendFactor == bfac(blend_zero_src1(k.blend[0].src_rgb)), "written output 1 without dual-source support counts as zero");
    fs->u_name = @"f3_u"; fs->u_dual = 1; fs->ulib = lib; fs->ulib_state = 1;
    d = pso_desc(&k, vs, fs, nil, 0);
    CHECK(d.fragmentFunction != nil && d.fragmentFunction != fs->fn, "the pipeline takes the dual-source specialization");
    CHECK(d.colorAttachments[0].sourceRGBBlendFactor == bfac(k.blend[0].src_rgb) && d.colorAttachments[0].destinationAlphaBlendFactor == bfac(k.blend[0].dst_a), "its source-1 factors are kept");
    id<MTLRenderPipelineState> legacy = [g_dev newRenderPipelineStateWithDescriptor:d error:&error], m4 = pso_build(d, 0, &error);
    CHECK(legacy != nil && m4 != nil, "the dual-source pipeline compiles on both paths");
    if (legacy && m4) { __fp16 a[4], b[4]; pixels(legacy, a); pixels(m4, b); CHECK(!memcmp(a, b, sizeof a), "both paths blend the same"); }
    k.cfmt[1] = MTLPixelFormatRGBA16Float; k.blend_en = 3; k.blend[1] = k.blend[0];
    d = pso_desc(&k, vs, fs, nil, 0);
    CHECK(d.fragmentFunction != nil && d.fragmentFunction != fs->fn && d.colorAttachments[1].writeMask == MTLColorWriteMaskNone && !d.colorAttachments[1].blendingEnabled, "output 1's attachment is left as it was");
    CHECK(pso_desc_has_src1_mrt(d), "SRC1+MRT descriptor is detected");
    // Metal 4 specialization accepts SRC1+MRT; whole (PSO_WHOLE) and MTLDevice paths refuse it with an NSError instead of hitting validateWithDevice:5101 SIGABRT.
    error = nil;
    id<MTLRenderPipelineState> mrt_ps = pso_build(d, 0, &error);
    if (pso4_on()) {
        CHECK(mrt_ps != nil, "Metal 4 specialization compiles SRC1+MRT");
        MTLRenderPipelineDescriptor *whole_d = [d copy]; whole_d.label = PSO_WHOLE;
        error = nil;
        CHECK(pso_build(whole_d, 0, &error) == nil && error != nil, "PSO_WHOLE refuses SRC1+MRT with NSError instead of aborting");
    } else {
        CHECK(mrt_ps == nil && error != nil, "MTLDevice refuses SRC1+MRT with NSError instead of aborting");
    }
    // Prewarm normalization (Cyberpunk 2077 shape: RG11B10Float + slot-2 R8Unorm with SRC1 on slot 0): dropping cfmt[1..7] makes it valid on MTLDevice.
    {
        pso_key ck = {0}; ck.samples = 1; ck.chmask = 0xf; ck.blend_en = 1;
        ck.cfmt[0] = MTLPixelFormatRG11B10Float; ck.cfmt[2] = MTLPixelFormatR8Unorm;
        ck.blend[0] = (blend_st){.src_rgb = NVN_BLEND_FUNC_ONE, .dst_rgb = NVN_BLEND_FUNC_SRC1_COLOR, .src_a = NVN_BLEND_FUNC_ONE, .dst_a = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA, .eq_rgb = 1, .eq_a = 1};
        CHECK(pso_key_keeps_src1_mrt(&ck, fs), "Cyberpunk-shaped SRC1+MRT key is recognized");
        pso_key_drop_mrt_for_dual(&ck);
        CHECK(!ck.cfmt[1] && !ck.cfmt[2] && !pso_key_keeps_src1_mrt(&ck, fs), "prewarm drop leaves color 0 only");
        MTLRenderPipelineDescriptor *cd = pso_desc(&ck, vs, fs, nil, 0);
        CHECK(!pso_desc_has_src1_mrt(cd), "normalized descriptor has no MRT");
        error = nil;
        CHECK([g_dev newRenderPipelineStateWithDescriptor:cd error:&error] != nil, "normalized Cyberpunk-shaped descriptor compiles on MTLDevice");
    }
    // End-to-end replay: {t0 (RGBA16Float), NULL, t2 (R8Unorm)} with pending clears on slot 0 & slot 2,
    // first draw SRC1 (must preserve slot-2 clear!), then normal MRT draw, then two consecutive SRC1 draws,
    // then a partial-scissor mid-pass clear on slot 2 while the color-0-only pass is open.
    {
        NvShader *fs_mrt = [NvShader new];
        fs_mrt->fn = fn4_note([lib newFunctionWithName:@"f4"], lib, @"f4", nil);
        fs_mrt->stage = 1; snprintf(fs_mrt->key, sizeof fs_mrt->key, "f4_b");
        fs_mrt->rf.color_known = 1; fs_mrt->rf.color_mask = 5;   // outputs 0 and 2
        vs->stage = 0; snprintf(vs->key, sizeof vs->key, "v_b");
        fs->stage = 1; snprintf(fs->key, sizeof fs->key, "f3_b");
        NvProg *pr_dual = [NvProg new]; pr_dual->sh[0] = vs; pr_dual->sh[1] = fs;
        NvProg *pr_mrt = [NvProg new]; pr_mrt->sh[0] = vs; pr_mrt->sh[1] = fs_mrt;
        static prog_t pg_dual = {.serial = 98001}, pg_mrt = {.serial = 98002};
        serial_put(pg_dual.serial, pr_dual); serial_put(pg_mrt.serial, pr_mrt);
        tex_t t0 = {.magic = MAGIC('T','E','X',0), .serial = 98100};
        t0.d = (nvn_texdesc){.width = 4, .height = 4, .depth = 1, .samples = 1, .levels = 1, .target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA16F};
        tex_t t2 = {.magic = MAGIC('T','E','X',0), .serial = 98102};
        t2.d = (nvn_texdesc){.width = 4, .height = 4, .depth = 1, .samples = 1, .levels = 1, .target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_R8};
        uint8_t *cmds; if (posix_memalign((void **)&cmds, getpagesize(), 65536)) abort();
        memset(cmds, 0, 65536); mtl_pool_add(cmds, 65536);
        size_t used = 0;
        #define EMIT(OP, X) do { size_t z = (8 + sizeof(X) + 7) & ~7ull; op_hdr h = {OP, (uint32_t)z}; memcpy(cmds + used, &h, 8); memcpy(cmds + used + 8, &(X), sizeof(X)); used += z; } while (0)
        // Phase 1: pending clears on slot 0 and slot 2 followed immediately by a SRC1 draw — slot 2's clear must land!
        p_set_rt rt = {.n = 3}; rt.color[0] = &t0; rt.color[2] = &t2; EMIT(OP_SET_RT, rt);
        p_viewports vp = {.n = 1}; vp.v[0][2] = 4; vp.v[0][3] = 4; EMIT(OP_VIEWPORTS, vp);
        p_scissor sc_full = {0, 0, 4, 4}; EMIT(OP_SCISSOR, sc_full);
        p_clear_color cc0 = {.index = 0, .mask = 0xf, .rgba = {0.5f, 0.5f, 0.5f, 0.5f}}; EMIT(OP_CLEAR_COLOR, cc0);
        p_clear_color cc2 = {.index = 2, .mask = 0xf, .rgba = {0.5f, 0.0f, 0.0f, 0.0f}}; EMIT(OP_CLEAR_COLOR, cc2);
        p_bind_state bs_c = {.kind = 1}; color_st cs_on = {1, NVN_LOGIC_OP_COPY, NVN_ALPHA_FUNC_ALWAYS}; memcpy(bs_c.bytes, &cs_on, sizeof cs_on); EMIT(OP_BIND_STATE, bs_c);
        p_bind_state bs_b = {.kind = 0}; blend_st b_src1 = {.target = 0, .src_rgb = NVN_BLEND_FUNC_ONE, .dst_rgb = NVN_BLEND_FUNC_SRC1_COLOR, .src_a = NVN_BLEND_FUNC_ONE, .dst_a = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA, .eq_rgb = 1, .eq_a = 1};
        memcpy(bs_b.bytes, &b_src1, sizeof b_src1); EMIT(OP_BIND_STATE, bs_b);
        p_bind_state bs_m = {.kind = 2}; chmask_st cm0 = {.mask = 0xf}; memcpy(bs_m.bytes, &cm0, sizeof cm0); EMIT(OP_BIND_STATE, bs_m);
        p_bind_program bp_d = {&pg_dual, 3}; EMIT(OP_BIND_PROGRAM, bp_d);
        p_draw dr = {.prim = 4, .count = 3, .instances = 1}; EMIT(OP_DRAW, dr);
        op_hdr end = {OP_END, 8}; memcpy(cmds + used, &end, 8);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(cmds);
        id<MTLBuffer> b0 = [g_dev newBufferWithLength:256 * 4 options:MTLResourceStorageModeShared];
        id<MTLBuffer> b2 = [g_dev newBufferWithLength:256 * 4 options:MTLResourceStorageModeShared];
        [blit() copyFromTexture:tex_mtl(&t0) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(4,4,1) toBuffer:b0 destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*4];
        [blit() copyFromTexture:tex_mtl(&t2) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(4,4,1) toBuffer:b2 destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*4];
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "phase 1 SRC1+MRT replay completes");
        const __fp16 *p0 = (const __fp16 *)b0.contents;
        const uint8_t *p2 = (const uint8_t *)b2.contents;
        // t0 = (0.125+0.5*0.5, 0.25+0.5*0.25, 0.5+0.5*0.125, 0.375+0.5*(1-0.375)) = (0.375, 0.375, 0.5625, 0.6875); t2 = round(0.5*255) = 128
        CHECK((float)p0[0] == 0.375f && (float)p0[1] == 0.375f && (float)p0[2] == 0.5625f && (float)p0[3] == 0.6875f, "phase 1 dual-source blend result matches");
        CHECK(p2[0] == 128, "phase 1 pending clear on slot 2 was preserved");

        // Phase 2: normal MRT draw -> two consecutive SRC1 draws -> partial-scissor clear on slot 2 while color-0-only pass is open.
        used = 0;
        EMIT(OP_SET_RT, rt); EMIT(OP_VIEWPORTS, vp); EMIT(OP_SCISSOR, sc_full);
        color_st cs_off = {0, NVN_LOGIC_OP_COPY, NVN_ALPHA_FUNC_ALWAYS}; memcpy(bs_c.bytes, &cs_off, sizeof cs_off); EMIT(OP_BIND_STATE, bs_c);
        chmask_st cm_all = {.mask = 0xfff}; memcpy(bs_m.bytes, &cm_all, sizeof cm_all); EMIT(OP_BIND_STATE, bs_m);
        p_bind_program bp_m = {&pg_mrt, 3}; EMIT(OP_BIND_PROGRAM, bp_m);
        EMIT(OP_DRAW, dr);   // writes t0=(0.25,0.25,0.25,1.0), t2=255
        memcpy(bs_c.bytes, &cs_on, sizeof cs_on); EMIT(OP_BIND_STATE, bs_c);
        EMIT(OP_BIND_STATE, bs_b);
        memcpy(bs_m.bytes, &cm0, sizeof cm0); EMIT(OP_BIND_STATE, bs_m);
        EMIT(OP_BIND_PROGRAM, bp_d);
        EMIT(OP_DRAW, dr);   // t0 = (0.125+0.25*0.5, 0.25+0.25*0.25, 0.5+0.25*0.125, ...) = (0.25, 0.3125, 0.53125, 1.0)
        EMIT(OP_DRAW, dr);   // consecutive SRC1 draw stays in the same color-0-only pass on MTLDevice
        p_scissor sc_part = {0, 0, 2, 2}; EMIT(OP_SCISSOR, sc_part);
        p_clear_color cc2p = {.index = 2, .mask = 0xf, .rgba = {0.25f, 0.0f, 0.0f, 0.0f}}; EMIT(OP_CLEAR_COLOR, cc2p);
        memcpy(cmds + used, &end, 8);
        #undef EMIT
        uint64_t p_before = g_stat_pass;
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(cmds);
        [blit() copyFromTexture:tex_mtl(&t0) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(4,4,1) toBuffer:b0 destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*4];
        [blit() copyFromTexture:tex_mtl(&t2) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(4,4,1) toBuffer:b2 destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*4];
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "phase 2 MRT + consecutive SRC1 + mid-pass clear completes");
        uint64_t passes_used = g_stat_pass - p_before;
        // Metal 4 stays in 1 pass; MTLDevice splits MRT (1) -> consecutive SRC1 (1) -> mid-pass slot-2 clear (1) = 3 passes (not 4).
        CHECK(passes_used == (pso4_on() ? 1u : 3u), "consecutive SRC1 draws share one color-0-only pass on MTLDevice and do not split on Metal 4");
        // After 2nd SRC1 draw on (0.25, 0.3125, 0.53125): r = 0.125 + 0.25*0.5 = 0.25, g = 0.25 + 0.3125*0.25 = 0.328125
        CHECK((float)p0[0] == 0.25f && fabsf((float)p0[1] - 0.328125f) < 0.002f, "phase 2 consecutive dual-source blend result matches");
        CHECK(p2[0] >= 63 && p2[0] <= 64 && p2[3 * 256 + 3] == 255, "phase 2 mid-pass slot-2 clear reopened MRT pass without losing outside pixels");
        mtl_pool_del(cmds); mtl_drain(); free(cmds);
    }
    k.cfmt[1] = 0; k.blend_en = 1; fs->u_name = nil; fs->u_dual = 0; fs->fn = fn4_note([lib newFunctionWithName:@"f"], lib, @"f", nil);
    k.blend[0] = (blend_st){.src_rgb=NVN_BLEND_FUNC_SRC1_COLOR, .dst_rgb=NVN_BLEND_FUNC_ONE, .src_a=NVN_BLEND_FUNC_ONE, .dst_a=NVN_BLEND_FUNC_ZERO, .eq_rgb=1, .eq_a=1};
    fs->rf.color_mask = 1; fs->rf.color_known = 0;
    CHECK(pso_desc(&k, vs, fs, nil, 0).colorAttachments[0].sourceRGBBlendFactor == bfac(k.blend[0].src_rgb), "unknown output map is preserved");
    CHECK(!pso4_on() || (pso_whole_on() ? (g_pb_built >= 5 && g_pb_spec >= 1) : g_pb_spec >= 5), "non-MRT dual-source built on Metal 4 and SRC1+MRT exercised Metal 4 base specialization");
    printf("missing secondary blend source: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
