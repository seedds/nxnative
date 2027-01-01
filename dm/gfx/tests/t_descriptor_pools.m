// A recorded descriptor index is resolved against the execution pool, including an inherited pool and a pool changed after a bind. Synthetic NVN commands and 3D images only.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#include <unistd.h>
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static void apply(NVNcommandHandle h) {
    size_t n; uint8_t *p = nvn_rec_linear(h, &n);
    for (size_t at = 0; at < n;) { op_hdr op; memcpy(&op, p + at, 8); if (op.op == OP_END) break; CHECK(state_op(op.op, p + at + 8), "recorded binding replays"); at += op.size; }
    free(p);
}
static unsigned pixel(tex_t *t) {
    id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    CHECK(b != nil, "image readback allocated"); if (!b) return 0;
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
    [bl copyFromTexture:tex_mtl(t) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(1,1,1)
        toBuffer:b destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256];
    [bl endEncoding]; [cb commit]; [cb waitUntilCompleted]; CHECK(cb.status == MTLCommandBufferStatusCompleted, "image readback completes");
    return ((const uint8_t *)b.contents)[0];
}
static uint64_t sampler_argument(NvShader *sh) {
    CHECK(encode_args(nil, sh, 5, 0), "sampler argument encodes");
    return *(const uint64_t *)((const uint8_t *)sh->ab_buf.contents + sh->ab_off);
}
static uint64_t sampu_argument(NvShader *sh) { args_dirty(5); return sampler_argument(sh); }   // the handle's word or its binding was written past the queue, and a block is reused while no binding changed
static void sampler_zero(const NVNsamplerPool sp[2], uint32_t *word) {
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct A { sampler s [[id(0)]]; };\n"
        "kernel void k(constant A&a [[buffer(0)]], texture2d<float> t [[texture(0)]], device float *out [[buffer(1)]]) {"
        "out[0] = t.sample(a.s, float2(0.5), level(0)).r;"
        "out[1] = t.sample(a.s, float2(-0.25, 0.5), level(0)).r; }" options:nil error:&error];
    CHECK(lib != nil, "sampler argument shader compiles"); if (!lib) return;
    NvShader *sh = [NvShader new]; sh->stage = 5; sh->fn = [lib newFunctionWithName:@"k"];
    sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0]; sh->arg_len = sh->ae.encodedLength;
    sh->rf.nb = 1; sh->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SAMPT, .reg = 0, .aid = 0};
    uint64_t zero = 0, dummy = dummy_samp_rid();
    mtl_sub_begin();
    for (int i = 0; i < 2; i++) {
        p_set_pool p = {.pool = (const dpool_t *)&sp[i]};
        state_op(OP_SET_SAMP_POOL, &p);
        const uint32_t handles[] = {3, 0, 0xffffffffu, 255u << 20 | 3u};
        for (size_t k = 0; k < sizeof handles / sizeof *handles; k++) {
            p_bind_tex1 t = {.stage = 5, .slot = 0, .h = handles[k]};
            state_op(OP_BIND_TEX1, &t);
            uint64_t rid = sampler_argument(sh);
            if (!k) {
                CHECK(rid && rid != dummy, "slot zero on a populated handle has its own Metal sampler");
                CHECK(!i || rid == zero, "both pools provide the same slot-zero descriptor");
                zero = rid;
            } else CHECK(rid == dummy, "unbound and invalid handles keep the dummy");
        }
        __unsafe_unretained id<MTLBuffer> pool = nil;
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(1, 0, 0, S.samp_base, &pool);
        os_unfair_lock_unlock(&g_rmu);
        const uint8_t *pbytes = pool.contents;
        const uint64_t *entries = (const uint64_t *)(pbytes + DMSH_POOL_HEAD);
        CHECK(entries[0] == zero, "both shader-indexed pools contain the reserved sampler");
        CHECK(entries[*(const uint32_t *)pbytes] == dummy, "pool table's out-of-range entry stays the dummy");
    }
    S.ubo[5][0] = (p_bind_buf){.addr = (uintptr_t)word, .size = sizeof *word};
    sh->rf.b[0].kind = NVN_RB_SAMPU;
    *word = 3;
    CHECK(sampu_argument(sh) == zero, "a combined uniform handle selects slot zero");
    *word = 0;
    CHECK(sampu_argument(sh) == dummy, "an empty uniform handle keeps the dummy");
    sh->rf.b[0].raw_id = 1;
    CHECK(sampu_argument(sh) == zero, "a readable sampler ID of zero selects slot zero");
    *word = 4096;
    CHECK(sampu_argument(sh) == dummy, "a raw sampler ID outside the handle field keeps the dummy");
    *word = 0;
    S.ubo[5][0].size = 0;
    CHECK(sampu_argument(sh) == dummy, "an unreadable sampler ID keeps the dummy");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "sampler argument submission completes");

    id<MTLComputePipelineState> pipe = [g_dev newComputePipelineStateWithFunction:sh->fn error:&error];
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR8Unorm width:2 height:1 mipmapped:NO];
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];
    id<MTLBuffer> args = [g_dev newBufferWithLength:sh->arg_len options:MTLResourceStorageModeShared];
    id<MTLBuffer> out = [g_dev newBufferWithLength:2 * sizeof(float) options:MTLResourceStorageModeShared];
    CHECK(pipe && tex && args && out, "sampler readback resources allocated"); if (!pipe || !tex || !args || !out) return;
    const uint8_t pixels[2] = {0, 255};
    [tex replaceRegion:MTLRegionMake2D(0, 0, 2, 1) mipmapLevel:0 withBytes:pixels bytesPerRow:2];
    memcpy(args.contents, &zero, sizeof zero);
    id<MTLCommandBuffer> cb = q_cb();
    id<MTLComputeCommandEncoder> en = [cb computeCommandEncoder];
    [en setComputePipelineState:pipe]; [en setTexture:tex atIndex:0];
    [en setBuffer:args offset:0 atIndex:0]; [en setBuffer:out offset:0 atIndex:1];
    [en dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "slot-zero sample completes on the GPU");
    const float *sample = out.contents;
    CHECK(fabsf(sample[0] - 0.5f) < 0.01f && sample[1] == 0, "slot zero interpolates texels and clamps outside the texture");
}
static void texture_zero(const NVNtexturePool tp[2], const NVNsamplerPool sp[2], uint32_t *word) {
    uint8_t *zmem = mmap(NULL, 32768, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(zmem != MAP_FAILED, "texture_zero backing allocated"); if (zmem == MAP_FAILED) return;
    memset(zmem, 0, 32768); mtl_pool_add(zmem, 32768);
    pool_t zp = {.magic = MAGIC('P','O','O','L'), .mem = zmem, .size = 32768, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_reg_tex(0, NULL, NULL); mtl_reg_tex(256, NULL, NULL);
    state_reset(); p_set_pool pt = {.pool = (dpool_t *)&tp[0]}; state_op(OP_SET_TEX_POOL, &pt);
    CHECK(bound_tex_id(0) < 0 && ubo_tex_id(0) < 0, "handle 0 remains unbound when slot 0 is empty");
    CHECK(bound_tex_id(5u << 20 | 0u) < 0 && ubo_tex_id(0x3f800000u) < 0, "unregistered texture slot 0 remains unbound");
    pt.pool = (dpool_t *)&tp[1]; state_op(OP_SET_TEX_POOL, &pt);
    CHECK(bound_tex_id(5u << 20 | 0u) < 0 && ubo_tex_id(0x3f800000u) < 0, "unregistered texture slot 0 in pool 1 remains unbound");
    CHECK(h_ser(0) == 0 && h_ser(bound_handle(5u << 20 | 0u)) == 0, "unregistered slot 0 resolves to serial 0 through h_ser");
    p_set_pool ps1 = {.pool = (dpool_t *)&sp[1]}; state_op(OP_SET_SAMP_POOL, &ps1);
    uint64_t clamped = bound_handle(0xffffffffu);
    CHECK((clamped & 0xfffffu) == 0xfffffu && bound_samp_id(clamped) == 4095 + 256, "bound_handle clamps low 20 bits at 0xfffff without carrying into sampler bits");
    CHECK(bound_handle(1ull << 32) == 0 && bound_tex_id(bound_handle(1ull << 32)) < 0, "upper-word-only handle stays unbound");
    mtl_sub_begin(); __unsafe_unretained id<MTLBuffer> pb = nil;
    os_unfair_lock_lock(&g_rmu);
    uint64_t a0 = pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &pb); id<MTLBuffer> pb0 = pb;
    uint64_t a1 = pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 256, &pb); id<MTLBuffer> pb1 = pb;
    uint64_t a_oob = pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, g_ntreg + 256, &pb);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "unregistered slot 0 pool tables commit");
    CHECK(a0 && a1 && a_oob && pb0 && pb1, "unregistered slot 0 and empty-tail pool tables exist");
    if (!pb0 || !pb1) { mtl_pool_del(zmem); munmap(zmem, 32768); return; }
    uint64_t d0 = ((const uint64_t *)((const uint8_t *)pb0.contents + DMSH_POOL_HEAD))[*(const uint32_t *)pb0.contents];
    uint64_t e0 = ((const uint64_t *)((const uint8_t *)pb0.contents + DMSH_POOL_HEAD))[0];
    uint64_t d1 = ((const uint64_t *)((const uint8_t *)pb1.contents + DMSH_POOL_HEAD))[*(const uint32_t *)pb1.contents];
    uint64_t e1 = ((const uint64_t *)((const uint8_t *)pb1.contents + DMSH_POOL_HEAD))[0];
    CHECK(e0 == d0 && e1 == d1, "unregistered pool slot 0 holds dummy resource");
    // Unregistered slot 0 in handle-table and RT-hazard consumers: null and sampler-only stay unbound.
    pt.pool = (dpool_t *)&tp[0]; state_op(OP_SET_TEX_POOL, &pt);
    memset(word, 0, 16); word[0] = 0; word[2] = 5u << 20 | 0u;
    S.ubo[5][0] = (p_bind_buf){.addr = (uint64_t)word, .size = 16};
    nvn_rbind htab_b = {.kind = NVN_RB_TEXH, .reg = 0, .off = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    mtl_sub_begin(); pb = nil;
    os_unfair_lock_lock(&g_rmu);
    uint64_t ha = htab_gpu(5, &htab_b, &pb); id<MTLBuffer> hb0 = pb;
    uint64_t hser0 = g_htab_last ? g_htab_last->ser[0] : 1, hser1 = g_htab_last ? g_htab_last->ser[1] : 1;
    os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "unregistered slot 0 htab commits");
    CHECK(ha && hb0 && hser0 == 0 && hser1 == 0, "unregistered slot 0 leaves null and sampler-only htab entries unbound");
    tex_t zt[2];
    for (int i = 0; i < 2; i++) {
        zt[i] = (tex_t){.magic = MAGIC('T','E','X',0), .has_layout = 1, .serial = nvn_new_serial(), .pool = &zp, .mem = zmem + 16384 * i, .off = 16384 * i};
        zt[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 4, .height = 4, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&zt[i].d, &zt[i].L);
        uint8_t *px = (uint8_t *)zt[i].mem;
        for (size_t k = 0; k + 3 < zt[i].L.size; k += 4) { px[k] = i ? 191 : 64; px[k + 1] = 0; px[k + 2] = 0; px[k + 3] = 255; }
        mtl_tex_init(&zt[i]); mtl_reg_tex(256 * i, &zt[i], NULL);
    }
    pt.pool = (dpool_t *)&tp[0]; state_op(OP_SET_TEX_POOL, &pt);
    CHECK(bound_tex_id(0) < 0 && ubo_tex_id(0) < 0 && bound_tex_id(bound_handle(1ull << 32)) < 0, "handle 0 and upper-word-only stay unbound after slot 0 is registered");
    CHECK(bound_tex_id(5u << 20 | 0u) == 0 && ubo_tex_id(0x3f800000u) == 0 && tid_ser(0) == zt[0].serial && h_ser(bound_handle(5u << 20 | 0u)) == zt[0].serial && h_ser(0) == 0, "pool 0 resolves registered slot 0");
    pt.pool = (dpool_t *)&tp[1]; state_op(OP_SET_TEX_POOL, &pt);
    CHECK(bound_tex_id(0) < 0 && ubo_tex_id(0) < 0, "handle 0 stays unbound in pool 1 after slot 0 is registered");
    CHECK(bound_tex_id(5u << 20 | 0u) == 256 && ubo_tex_id(0x3f800000u) == 256 && tid_ser(256) == zt[1].serial && h_ser(bound_handle(5u << 20 | 0u)) == zt[1].serial, "pool 1 resolves registered slot 0");
    mtl_sub_begin(); pb = nil;
    os_unfair_lock_lock(&g_rmu);
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &pb); pb0 = pb;
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 256, &pb); pb1 = pb;
    os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "registered slot 0 pool tables commit");
    CHECK(pb0 && pb1, "registered slot 0 pool tables exist");
    if (!pb0 || !pb1) { mtl_reg_tex(0, NULL, NULL); mtl_reg_tex(256, NULL, NULL); mtl_pool_del(zmem); munmap(zmem, 32768); return; }
    e0 = ((const uint64_t *)((const uint8_t *)pb0.contents + DMSH_POOL_HEAD))[0];
    e1 = ((const uint64_t *)((const uint8_t *)pb1.contents + DMSH_POOL_HEAD))[0];
    CHECK(e0 && e1 && e0 != d0 && e1 != d1 && e0 != e1, "registered pool slot 0 entries are distinct real textures");
    // Registered slot 0 in htab_gpu, draw_samples_rt, img_pool_gpu, and treg_res_check.
    pt.pool = (dpool_t *)&tp[0]; state_op(OP_SET_TEX_POOL, &pt);
    mtl_sub_begin(); pb = nil;
    os_unfair_lock_lock(&g_rmu);
    ha = htab_gpu(5, &htab_b, &pb); id<MTLBuffer> hb1 = pb;
    hser0 = g_htab_last ? g_htab_last->ser[0] : 1; hser1 = g_htab_last ? g_htab_last->ser[1] : 0;
    os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "registered slot 0 htab commits");
    CHECK(ha && hb1 && hser0 == 0 && hser1 == zt[0].serial, "htab_gpu keeps null entry 0 unbound and resolves slot-0 entry 1");
    NvShader *fsh = [NvShader new]; fsh->stage = 1; fsh->rf.nb = 1;
    fsh->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    NvProg *fprog = [NvProg new]; fprog->sh[1] = fsh;
    R.rt = (p_set_rt){.n = 1, .color = {&zt[0]}};
    S.tex[1][0] = 0; CHECK(!draw_samples_rt(fprog), "draw_samples_rt keeps null handle unbound when slot 0 is registered");
    S.tex[1][0] = 5u << 20 | 0u; CHECK(draw_samples_rt(fprog), "draw_samples_rt detects RT hazard on registered texture slot 0");
    S.tex[1][0] = 0; R.rt = (p_set_rt){0};
    { int prev_rc = g_res_check_on; g_res_check_on = 1; treg_res_check(); g_res_check_on = prev_rc; }
    mtl_reg_image(0, &zt[0], NULL);
    nvn_rbind ip_b = {.kind = NVN_RB_IMGP, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .rw = 0};
    mtl_sub_begin(); pb = nil;
    os_unfair_lock_lock(&g_rmu);
    uint64_t ipa = img_pool_gpu(&ip_b, 0, &pb); id<MTLBuffer> ipb = pb;
    os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "registered slot 0 img_pool commits");
    if (ipa && ipb) {
        uint64_t id0 = ((const uint64_t *)((const uint8_t *)ipb.contents + DMSH_POOL_HEAD))[*(const uint32_t *)ipb.contents];
        uint64_t ie0 = ((const uint64_t *)((const uint8_t *)ipb.contents + DMSH_POOL_HEAD))[0];
        CHECK(ie0 && ie0 != id0, "img_pool_gpu populates registered slot 0");
    } else CHECK(0, "img_pool_gpu returns a buffer for registered slot 0");
    mtl_reg_tex(0, &zt[0], NULL);
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct spvPool_tp { uint n; ulong seen; array<texture2d<float>, 1> e; };\n"
        "struct A { texture2d<float> t [[id(0)]]; texture2d<float> tu [[id(1)]]; constant spvPool_tp *tp [[id(2)]]; };\n"
        "kernel void k0(constant A &a [[buffer(0)]], device uint4 *out [[buffer(1)]]) {\n"
        "    uint r_t  = (uint)(a.t.read(uint2(0)).x * 255.0f + 0.5f);\n"
        "    uint r_tu = (uint)(a.tu.read(uint2(0)).x * 255.0f + 0.5f);\n"
        "    uint r_tp = (uint)(a.tp->e[0].read(uint2(0)).x * 255.0f + 0.5f);\n"
        "    out[0] = uint4(r_t, r_tu, r_tp, 0);\n"
        "}\n" options:nil error:&error];
    CHECK(lib != nil, "texture slot 0 kernel compiles"); if (!lib) { mtl_reg_tex(0, NULL, NULL); mtl_reg_tex(256, NULL, NULL); mtl_pool_del(zmem); return; }
    NvShader *sh = [NvShader new]; sh->stage = 5; strcpy(sh->key, "0123456789abcde0_b");
    sh->fn = [lib newFunctionWithName:@"k0"]; sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0]; sh->arg_len = sh->ae.encodedLength;
    char message[256];
    CHECK(!nvn_refl_from_json(@{@"route": @"B", @"bindings": @[
        @{@"kind": @"tex", @"reg": @0, @"arg_id": @0, @"msl_type": @"texture2d<float>"},
        @{@"kind": @"tex_ubo", @"reg": @0, @"off": @0, @"arg_id": @1, @"msl_type": @"texture2d<float>"},
        @{@"kind": @"tex_pool", @"arg_id": @2, @"elem": @"texture2d<float>"}
    ]}, &sh->rf, message, sizeof message), "texture slot 0 reflection converts");
    id<MTLComputePipelineState> pipeline = [g_dev newComputePipelineStateWithFunction:sh->fn error:&error];
    CHECK(pipeline != nil, "texture slot 0 pipeline compiles"); if (!pipeline) { mtl_reg_tex(0, NULL, NULL); mtl_reg_tex(256, NULL, NULL); mtl_pool_del(zmem); return; }
    id<MTLBuffer> out = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared]; res_add(out);
    memset(word, 0, 16); S.ubo[5][0] = (p_bind_buf){.addr = (uint64_t)word, .size = 16};
    const uint64_t tex_h[3] = {0, 5u << 20 | 0u, (1ull << 32) | (5u << 20 | 0u)};
    const uint32_t ubo_h[3] = {0, 5u << 20 | 0u, 0x3f800000u};
    const uint32_t exp_t[3] = {0, 64, 191}, exp_tp[3] = {64, 64, 191};
    for (int i = 0; i < 3; i++) {
        pt.pool = (dpool_t *)&tp[i == 2 ? 1 : 0]; state_op(OP_SET_TEX_POOL, &pt);
        S.tex[5][0] = tex_h[i]; word[0] = ubo_h[i];
        mtl_sub_begin(); encode_args(nil, sh, 5, 0);
        id<MTL4ComputeCommandEncoder> en = dispatch_enc(); enc_c_pso(en, pipeline);
        CHECK(encode_args((id<MTLCommandEncoder>)en, sh, 5, 0), "texture slot 0 binding encodes");
        enc_c_args(en, out.gpuAddress + 16 * i, 1); enc_c_dispatch(en, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1));
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "texture slot 0 dispatch completes");
    }
    const uint32_t *r = (const uint32_t *)out.contents;
    for (int i = 0; i < 3; i++) {
        uint32_t got_t = r[4 * i], got_tu = r[4 * i + 1], got_tp = r[4 * i + 2];
        if (got_t != exp_t[i] || got_tu != exp_t[i] || got_tp != exp_tp[i])
            fprintf(stderr, "texture_zero case %d: got (%u, %u, %u), want (%u, %u, %u)\n", i, got_t, got_tu, got_tp, exp_t[i], exp_t[i], exp_tp[i]);
        CHECK(got_t == exp_t[i] && got_tu == exp_t[i] && got_tp == exp_tp[i], "GPU samples registered texture slot 0 across tex, tex_ubo and tex_pool");
    }
    mtl_reg_tex(0, NULL, NULL); mtl_reg_tex(256, NULL, NULL);
    mtl_pool_del(zmem);
    munmap(zmem, 32768);
}
static void sampler_lifetime(const NVNsamplerPool *sp) {
    NVNsamplerBuilder sb = {0}; NVNsampler s_border = {0}, s_clamp = {0}, s_repeat = {0};
    const float custom_border[4] = {0.25f, 0.5f, 0.75f, 1.0f};
    h_nvnSamplerBuilderSetDefaults(&sb);
    h_nvnSamplerBuilderSetWrapMode(&sb, NVN_WRAP_MODE_CLAMP_TO_BORDER, NVN_WRAP_MODE_CLAMP_TO_BORDER, NVN_WRAP_MODE_CLAMP_TO_BORDER);
    h_nvnSamplerBuilderSetBorderColor(&sb, custom_border);
    h_nvnSamplerInitialize(&s_border, &sb);
    h_nvnSamplerBuilderSetDefaults(&sb);
    h_nvnSamplerBuilderSetMinMagFilter(&sb, NVN_MIN_FILTER_NEAREST, NVN_MAG_FILTER_NEAREST);
    h_nvnSamplerBuilderSetWrapMode(&sb, NVN_WRAP_MODE_CLAMP_TO_EDGE, NVN_WRAP_MODE_CLAMP_TO_EDGE, NVN_WRAP_MODE_CLAMP_TO_EDGE);
    h_nvnSamplerInitialize(&s_clamp, &sb);
    h_nvnSamplerBuilderSetWrapMode(&sb, NVN_WRAP_MODE_REPEAT, NVN_WRAP_MODE_REPEAT, NVN_WRAP_MODE_REPEAT);
    h_nvnSamplerInitialize(&s_repeat, &sb);

    int base = nvn_dpool_base(sp, 0), sid_b = base + 11, sid_c = base + 12;
    h_nvnSamplerPoolRegisterSampler(sp, 11, &s_border);
    void *view0 = NULL, *twin0 = NULL; uint64_t rid0 = 0, gen0 = 0;
    @autoreleasepool {
        os_unfair_lock_lock(&g_rmu);
        CHECK(samp_by_id(sid_b) != nil, "border-emulated sampler materializes");
        view0 = g_sview[sid_b]; twin0 = g_sview_w[sid_b]; rid0 = g_srid[sid_b];
        os_unfair_lock_unlock(&g_rmu);
    }
    CHECK(view0 != NULL && twin0 != NULL && rid0 != 0, "border-emulated sampler keeps primary and twin Metal states");
    gen0 = atomic_load(&g_reg_gen);
    h_nvnSamplerPoolRegisterSampler(sp, 11, &s_border);
    CHECK(g_sview[sid_b] == view0 && g_sview_w[sid_b] == twin0 && g_srid[sid_b] == rid0, "identical sampler re-registration keeps existing Metal states");
    CHECK(atomic_load(&g_reg_gen) == gen0, "identical sampler re-registration does not bump registration generation");

    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct A { sampler s [[id(0)]]; texture2d<float> t [[id(1)]]; device float *out [[id(2)]]; };\n"
        "kernel void k(constant A&a [[buffer(0)]], constant uint &idx [[buffer(1)]]) {"
        "a.out[idx] = a.t.sample(a.s, float2(-0.25, 0.5), level(0)).r; }" options:nil error:&error];
    CHECK(lib != nil, "sampler lifetime shader compiles"); if (!lib) return;
    NvShader *sh = [NvShader new]; sh->stage = 5; strcpy(sh->key, "1122334455667788_b");
    sh->fn = [lib newFunctionWithName:@"k"];
    sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0]; sh->arg_len = sh->ae.encodedLength;
    sh->rf.nb = 1; sh->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SAMPT, .reg = 0, .aid = 0};
    id<MTLComputePipelineState> pipe = [g_dev newComputePipelineStateWithFunction:sh->fn error:&error];
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR8Unorm width:2 height:1 mipmapped:NO];
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];
    id<MTLBuffer> out = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    id<MTLBuffer> idx_buf = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    CHECK(pipe && tex && out && idx_buf, "sampler lifetime GPU resources allocated");
    if (!pipe || !tex || !out || !idx_buf) return;
    const uint8_t pixels[2] = {0, 255};
    [tex replaceRegion:MTLRegionMake2D(0, 0, 2, 1) mipmapLevel:0 withBytes:pixels bytesPerRow:2];
    memset(out.contents, 0xaa, 16);
    ((uint32_t *)idx_buf.contents)[0] = 0;
    ((uint32_t *)idx_buf.contents)[64] = 1;
    res_add(tex); res_add(out); res_add(idx_buf);

    h_nvnSamplerPoolRegisterSampler(sp, 12, &s_clamp);
    p_set_pool ps = {.pool = (const dpool_t *)sp}; state_op(OP_SET_SAMP_POOL, &ps);
    p_bind_tex1 bt = {.stage = 5, .slot = 0, .h = 12u << 20 | 1u}; state_op(OP_BIND_TEX1, &bt);

    __weak id<MTLSamplerState> weak_clamp = nil, weak_border = nil, weak_twin = nil;
    mtl_sub_begin();
    @autoreleasepool {
        os_unfair_lock_lock(&g_rmu);
        weak_border = (__bridge id<MTLSamplerState>)g_sview[sid_b];
        weak_twin = (__bridge id<MTLSamplerState>)g_sview_w[sid_b];
        os_unfair_lock_unlock(&g_rmu);
        id<MTL4ComputeCommandEncoder> en = dispatch_enc();
        enc_c_pso(en, pipe);
        CHECK(encode_args((id<MTLCommandEncoder>)en, sh, 5, 0), "first sampler argument encodes");
        uint64_t *arg0 = (uint64_t *)(void *)((uint8_t *)sh->ab_buf.contents + sh->ab_off);
        arg0[1] = tex.gpuResourceID._impl; arg0[2] = out.gpuAddress;
        enc_c_args(en, idx_buf.gpuAddress, 1);
        enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
        os_unfair_lock_lock(&g_rmu);
        weak_clamp = (__bridge id<MTLSamplerState>)g_sview[sid_c];
        os_unfair_lock_unlock(&g_rmu);
    }
    // Overwrite both slots while the submission is still open and materialize the replacement sampler.
    h_nvnSamplerPoolRegisterSampler(sp, 12, &s_repeat);
    h_nvnSamplerPoolRegisterSampler(sp, 11, &s_repeat);
    @autoreleasepool {
        os_unfair_lock_lock(&g_rmu);
        CHECK(samp_by_id(sid_c) != nil, "replacement sampler materializes");
        os_unfair_lock_unlock(&g_rmu);
    }
    CHECK(weak_clamp != nil && weak_border != nil && weak_twin != nil, "retired sampler states stay alive while the open submission has not completed");
    @autoreleasepool {
        id<MTL4ComputeCommandEncoder> en = dispatch_enc();
        enc_c_pso(en, pipe);
        CHECK(encode_args((id<MTLCommandEncoder>)en, sh, 5, 0), "second sampler argument encodes with replacement");
        uint64_t *arg1 = (uint64_t *)(void *)((uint8_t *)sh->ab_buf.contents + sh->ab_off);
        arg1[1] = tex.gpuResourceID._impl; arg1[2] = out.gpuAddress;
        enc_c_args(en, idx_buf.gpuAddress + 256, 1);
        enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
    }
    uint64_t f = mtl_sub_commit();
    CHECK(mtl_wait(f, 5000000000ull) && !mtl_last_commit_error(), "sampler lifetime submission completes");
    const float *res = out.contents;
    CHECK(res[0] == 0.0f && res[1] == 1.0f, "in-flight draw keeps its encoded sampler while the following draw uses the replacement");
    defer_drain_wait();
    CHECK(weak_clamp == nil && weak_border == nil && weak_twin == nil, "retired sampler states are released after the GPU fence completes");

    // Pool finalization while a submission is open must also defer-release live sampler states.
    NVNsamplerPool tmp_sp = {0};
    CHECK(h_nvnSamplerPoolInitialize(&tmp_sp, NULL, 0, 256), "temporary sampler pool initializes");
    int tmp_sid = nvn_dpool_base(&tmp_sp, 0) + 7;
    h_nvnSamplerPoolRegisterSampler(&tmp_sp, 7, &s_clamp);
    __weak id<MTLSamplerState> weak_fin = nil;
    mtl_sub_begin();
    @autoreleasepool {
        os_unfair_lock_lock(&g_rmu);
        weak_fin = samp_by_id(tmp_sid);
        os_unfair_lock_unlock(&g_rmu);
    }
    h_nvnSamplerPoolFinalize(&tmp_sp);
    CHECK(weak_fin != nil, "sampler pool finalize defers releasing a live sampler while a submission is open");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "pool-finalize submission completes");
    defer_drain_wait();
    CHECK(weak_fin == nil, "finalized sampler state is released once the submission finishes");

    res_remove(tex); res_remove(out); res_remove(idx_buf);
    h_nvnSamplerFinalize(&s_border); h_nvnSamplerFinalize(&s_clamp); h_nvnSamplerFinalize(&s_repeat);
}

static void many_pools(const tex_t *texture) {
    NVNtexturePool tp[20]; NVNsamplerPool sp[20];
    NVNsamplerBuilder builder = {0};
    h_nvnSamplerBuilderSetDefaults(&builder);
    int tb[20], sb[20];
    for (int i = 0; i < 20; i++) {
        if (!h_nvnTexturePoolInitialize(&tp[i], NULL, 0, 264) ||
            !h_nvnSamplerPoolInitialize(&sp[i], NULL, 0, 264)) {
            CHECK(0, "twenty pools of each kind initialize");
            return;
        }
        tb[i] = nvn_dpool_base(&tp[i], 1);
        sb[i] = nvn_dpool_base(&sp[i], 0);
        CHECK(!i || (tb[i] >= tb[i-1] + 264 && sb[i] >= sb[i-1] + 264), "live ranges are disjoint");
    }
    h_nvnTexturePoolRegisterImage(&tp[17], 263, (const NVNtexture *)texture, NULL);
    h_nvnSamplerPoolRegisterSamplerBuilder(&sp[17], 263, &builder);
    CHECK(g_treg[tb[17] + 263].ok && g_sreg_ok[sb[17] + 263], "each pool receives its own registrations");
    h_nvnTexturePoolFinalize(&tp[17]);
    h_nvnSamplerPoolFinalize(&sp[17]);
    CHECK(h_nvnTexturePoolInitialize(&tp[17], NULL, 0, 264) &&
          h_nvnSamplerPoolInitialize(&sp[17], NULL, 0, 264), "a second lifetime can reuse the pool objects");
    CHECK(nvn_dpool_base(&tp[17], 1) == tb[17] && nvn_dpool_base(&sp[17], 0) == sb[17], "the freed ranges are reused");
    CHECK(!g_treg[tb[17] + 263].ok && !g_sreg_ok[sb[17] + 263], "reused ranges start empty");
    for (int i = 0; i < 20; i++) {
        h_nvnTexturePoolFinalize(&tp[i]);
        h_nvnSamplerPoolFinalize(&sp[i]);
    }
}

// Pokémon FireRed creates its only texture pool with the device's maximum size (MAX_TEXTURE_POOL_SIZE, 2^20) in unzeroed storage.
// Verify full 2^20 single-pool support (including slot 0xfffff), multi-pool 0xfffff exclusion, refused-pool zeroing on both
// refusal paths, and out-of-range/refused registration dropping across textures, images and samplers.
static void full_size_pool(const tex_t *texture) {
    dpool_table saved_tpb = g_tpb, saved_spb = g_spb;
    int saved_tpool_n = g_tpool_n, saved_spool_n = g_spool_n;
    g_tpb = (dpool_table){0}; g_spb = (dpool_table){0};
    mtl_reg_tex(256, NULL, NULL); mtl_reg_tex(257, NULL, NULL);

    NVNtexturePool tp; memset(&tp, 0xa5, sizeof tp);
    CHECK(h_nvnTexturePoolInitialize(&tp, NULL, 0, 1 << 20), "a texture pool of the device's maximum size initializes");
    CHECK(h_nvnTexturePoolGetSize(&tp) == (1 << 20) && nvn_dpool_base(&tp, 1) == 0, "a full-size texture pool keeps its exact size at base 0");
    h_nvnTexturePoolRegisterTexture(&tp, 256, (const NVNtexture *)texture, NULL);
    h_nvnTexturePoolRegisterTexture(&tp, (1 << 20) - 1, (const NVNtexture *)texture, NULL);
    CHECK(256 < g_ntreg && g_treg[256].ok && (1 << 20) - 1 < g_ntreg && g_treg[(1 << 20) - 1].ok, "full-size texture pool accepts registrations through 0xfffff");
    os_unfair_lock_lock(&g_rmu);
    void *top_view = tex_by_id_ref((1 << 20) - 1);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(top_view != NULL, "slot 0xfffff in a full-size texture pool resolves instead of reading as out-of-pool");
    h_nvnTexturePoolRegisterTexture(&tp, -1, (const NVNtexture *)texture, NULL);
    h_nvnTexturePoolRegisterTexture(&tp, 1 << 20, (const NVNtexture *)texture, NULL);
    CHECK((1 << 20) < g_ntreg && !g_treg[1 << 20].ok, "out-of-range texture registrations are dropped");

    // Table-full refusal path: a second texture pool while the 2^20 pool is live must still be written empty.
    NVNtexturePool full; memset(&full, 0xa5, sizeof full);
    CHECK(!h_nvnTexturePoolInitialize(&full, NULL, 0, 256), "a second texture pool while 2^20 is live is refused");
    CHECK(h_nvnTexturePoolGetSize(&full) == 0 && nvn_dpool_base(&full, 1) == 0, "a table-full refused pool is written empty");
    h_nvnTexturePoolRegisterTexture(&full, 257, (const NVNtexture *)texture, NULL);
    h_nvnTexturePoolRegisterImage(&full, 257, (const NVNtexture *)texture, NULL);
    CHECK(!g_treg[257].ok, "texture and image registrations into a table-full refused pool are dropped");
    h_nvnTexturePoolFinalize(&full);

    h_nvnTexturePoolFinalize(&tp);
    CHECK(!g_treg[256].ok && !g_treg[(1 << 20) - 1].ok, "finalizing a full-size pool clears its registrations including 0xfffff");
    CHECK(h_nvnTexturePoolInitialize(&tp, NULL, 0, 1 << 20) && nvn_dpool_base(&tp, 1) == 0, "a finalized full-size pool range can be reused");
    h_nvnTexturePoolFinalize(&tp);

    // Invalid-size refusal path.
    NVNtexturePool bad; memset(&bad, 0xa5, sizeof bad);
    CHECK(!h_nvnTexturePoolInitialize(&bad, NULL, 0, (1 << 20) + 1), "a texture pool past the maximum is refused");
    CHECK(h_nvnTexturePoolGetSize(&bad) == 0 && nvn_dpool_base(&bad, 1) == 0, "an oversized refused pool is written empty");
    h_nvnTexturePoolRegisterTexture(&bad, 256, (const NVNtexture *)texture, NULL);
    h_nvnTexturePoolRegisterImage(&bad, 256, (const NVNtexture *)texture, NULL);
    CHECK(!g_treg[256].ok, "texture and image registrations into an oversized refused pool are dropped");
    h_nvnTexturePoolFinalize(&bad);

    // Multi-pool ranges must keep 0xfffff outside the host table on both fresh allocation and range reuse.
    free(g_tpb.ranges); g_tpb = (dpool_table){0};
    NVNtexturePool p0, p1, p2; memset(&p0, 0xa5, sizeof p0); memset(&p1, 0xa5, sizeof p1); memset(&p2, 0xa5, sizeof p2);
    CHECK(h_nvnTexturePoolInitialize(&p0, NULL, 0, 256), "first multi-pool initializes");
    CHECK(h_nvnTexturePoolInitialize(&p1, NULL, 0, (1 << 20) - 256) && nvn_dpool_base(&p1, 1) == 256, "a non-zero-base texture pool whose IDs would reach 0xfffff initializes");
    h_nvnTexturePoolRegisterTexture(&p1, 0xfffff - 256, (const NVNtexture *)texture, NULL);
    CHECK(h_nvnTexturePoolInitialize(&p2, NULL, 0, 256), "dropping 0xfffff on a non-zero-base part pool does not bloat its range across the rest of the table");
    h_nvnTexturePoolFinalize(&p2);
    h_nvnTexturePoolRegisterTexture(&p1, 0xffffe - 256, (const NVNtexture *)texture, NULL);
    CHECK(!g_treg[0xfffff].ok && g_treg[0xffffe].ok, "its ID that would be 0xfffff is dropped, the one before it is not");
    h_nvnTexturePoolFinalize(&p1);
    CHECK(!g_treg[0xffffe].ok, "finalizing it clears what it registered");
    memset(&p1, 0xa5, sizeof p1);
    CHECK(h_nvnTexturePoolInitialize(&p1, NULL, 0, (1 << 20) - 257), "a non-zero-base texture pool stopping before 0xfffff initializes");
    h_nvnTexturePoolFinalize(&p1);
    memset(&p1, 0xa5, sizeof p1);
    CHECK(h_nvnTexturePoolInitialize(&p1, NULL, 0, (1 << 20) - 256) && nvn_dpool_base(&p1, 1) == 256, "the range is used again");
    h_nvnTexturePoolRegisterTexture(&p1, 0xfffff - 256, (const NVNtexture *)texture, NULL);
    CHECK(!g_treg[0xfffff].ok, "a range used again still keeps 0xfffff out");
    h_nvnTexturePoolFinalize(&p1); h_nvnTexturePoolFinalize(&p0);

    // Twice the size has no room beside the other pool, but the size that the ID needs has
    free(g_tpb.ranges); g_tpb = (dpool_table){0};
    CHECK(h_nvnTexturePoolInitialize(&p0, NULL, 0, 1 << 20) && h_nvnTexturePoolInitialize(&p1, NULL, 0, 1 << 20), "two full-size pools initialize");
    h_nvnTexturePoolRegisterTexture(&p0, 3, (const NVNtexture *)texture, NULL); h_nvnTexturePoolRegisterTexture(&p1, 3, (const NVNtexture *)texture, NULL);
    h_nvnTexturePoolRegisterTexture(&p0, 700000, (const NVNtexture *)texture, NULL);
    const int b0 = nvn_dpool_base(&p0, 1), b1 = nvn_dpool_base(&p1, 1);
    CHECK(b0 != 0 && g_treg[b0 + 700000].ok && g_treg[b0 + 3].ok && g_treg[b1 + 3].ok, "an ID past half the table is registered beside another full-size pool");
    h_nvnTexturePoolRegisterTexture(&p0, 1000000, (const NVNtexture *)texture, NULL);
    CHECK(nvn_dpool_base(&p0, 1) == b0 && g_treg[b0 + 1000000].ok && g_treg[b0 + 3].ok, "and a higher one that has room in place");
    h_nvnTexturePoolFinalize(&p1); h_nvnTexturePoolFinalize(&p0);

    // Pools that fit fill the table: the next one is refused, whatever its size
    free(g_tpb.ranges); g_tpb = (dpool_table){0};
    CHECK(h_nvnTexturePoolInitialize(&p0, NULL, 0, 1 << 19) && h_nvnTexturePoolInitialize(&p1, NULL, 0, (1 << 19) - 1) &&
          nvn_dpool_base(&p0, 1) == 0 && nvn_dpool_base(&p1, 1) == 1 << 19, "two pools that fit whole lie one after the other");
    for (int i = 0; i < 2; i++) {
        memset(&full, 0xa5, sizeof full);
        CHECK(!h_nvnTexturePoolInitialize(&full, NULL, 0, i ? 1 << 20 : 256) && h_nvnTexturePoolGetSize(&full) == 0 && nvn_dpool_base(&full, 1) == 0, "a pool the full table has no ID for is refused and written empty");
    }
    h_nvnTexturePoolFinalize(&p1); h_nvnTexturePoolFinalize(&p0);

    // Sampler pool refusal and out-of-range registration guards.
    mtl_reg_samp(256, NULL);
    NVNsamplerBuilder sb = {0}; h_nvnSamplerBuilderSetDefaults(&sb);
    NVNsampler s = {0}; h_nvnSamplerInitialize(&s, &sb);
    NVNsamplerPool bad_sp; memset(&bad_sp, 0xa5, sizeof bad_sp);
    CHECK(!h_nvnSamplerPoolInitialize(&bad_sp, NULL, 0, 1 << 20), "a sampler pool at 2^20 is refused");
    CHECK(h_nvnSamplerPoolGetSize(&bad_sp) == 0 && nvn_dpool_base(&bad_sp, 0) == 0, "a refused sampler pool is written empty");
    h_nvnSamplerPoolRegisterSampler(&bad_sp, 256, &s);
    h_nvnSamplerPoolRegisterSamplerBuilder(&bad_sp, 256, &sb);
    CHECK(256 >= g_nsreg || !g_sreg_ok[256], "sampler registrations into a refused pool are dropped");
    NVNsamplerPool ok_sp; memset(&ok_sp, 0xa5, sizeof ok_sp);
    CHECK(h_nvnSamplerPoolInitialize(&ok_sp, NULL, 0, 256), "a valid sampler pool initializes");
    h_nvnSamplerPoolRegisterSampler(&ok_sp, 256, &s);
    h_nvnSamplerPoolRegisterSamplerBuilder(&ok_sp, 256, &sb);
    CHECK(256 >= g_nsreg || !g_sreg_ok[256], "out-of-range sampler registrations are dropped");
    h_nvnSamplerPoolFinalize(&ok_sp);
    h_nvnSamplerFinalize(&s);

    free(g_tpb.ranges); g_tpb = saved_tpb;
    free(g_spb.ranges); g_spb = saved_spb;
    mtl_set_tex_pool_n(saved_tpool_n);
    mtl_set_samp_pool_n(saved_spool_n);
}

// Ys X: Nordics makes three texture pools of the maximum size and binds one a frame in turn. Each has IDs of its own; one that outgrows its range of the host table while
// another follows gets another range between two submissions, and the queues that have it bound follow. The image written through ID 3 shows which registration a dispatch used.
static NvProg *g_wprog; static NvShader *g_wsh; static id<MTLComputePipelineState> g_wpipe;
static void write_image(const NVNtexturePool *pool, float v) {   // inside a submission; pool NULL: the one the queue has
    if (pool) { p_set_pool pt = {.pool = (const dpool_t *)pool}; state_op(OP_SET_TEX_POOL, &pt); }
    S.img[5][0] = 3; args_dirty(5);
    id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; *(float *)b.contents = v; res_add(b); defer_obj_release(b);
    image_prepare(g_wprog, 0x20); encode_args(nil, g_wsh, 5, 0);
    id<MTL4ComputeCommandEncoder> en = dispatch_enc(); enc_c_pso(en, g_wpipe); CHECK(encode_args((id<MTLCommandEncoder>)en, g_wsh, 5, 0), "image binding encodes");
    enc_c_args(en, b.gpuAddress, 1); enc_c_dispatch(en, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1));
}
static void sub_done(void) { CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "submission completes"); }
static uint64_t id_ser(int id) { return h_ser(bound_handle((uint64_t)id)); }   // the texture an ID of the bound pool names
typedef struct { const NVNtexturePool *pool; tex_t *t; } reg_args;
static void *reg_thread(void *p) {   // the game's thread, while the replay's works: ID 5000 is past the pool's range
    const reg_args *a = p;
    h_nvnTexturePoolRegisterImage(a->pool, 5000, (const NVNtexture *)&a->t[3], NULL);
    h_nvnTexturePoolRegisterImage(a->pool, 3, (const NVNtexture *)&a->t[4], NULL);
    return NULL;
}
static void full_size_pools(void) {
    enum { N = 6, STEP = 16384 };
    dpool_table saved_tpb = g_tpb; int saved_tpool_n = g_tpool_n; g_tpb = (dpool_table){0};
    for (int i = 0; i < g_ntreg; i++) mtl_reg_tex(i, NULL, NULL);
    uint8_t *mem = mmap(NULL, N * STEP, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(mem != MAP_FAILED, "image storage for the full-size pools"); if (mem == MAP_FAILED) return;
    mtl_pool_add(mem, N * STEP);
    tex_t t[N]; NVNtexturePool tp[3]; int base[3];
    for (int i = 0; i < N; i++) { t[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = nvn_new_serial(), .mem = mem + i * STEP, .off = i * STEP};
        t[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_3D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_IMAGE, .width = 4, .height = 4, .depth = 4, .levels = 1, .samples = 1};
        nvn_tex_layout(&t[i].d, &t[i].L); mtl_tex_init(&t[i]); }
    #define REG(p, id, n) h_nvnTexturePoolRegisterImage(&tp[p], id, (const NVNtexture *)&t[n], NULL)
    memset(tp, 0xa5, sizeof tp);
    for (int i = 0; i < 3; i++) CHECK(h_nvnTexturePoolInitialize(&tp[i], NULL, 0, 1 << 20) && h_nvnTexturePoolGetSize(&tp[i]) == 1 << 20, "each of three full-size texture pools initializes");
    for (int i = 0; i < 3; i++) { base[i] = nvn_dpool_base(&tp[i], 1); REG(i, 3, i); }
    CHECK(base[0] == 0 && base[1] != base[0] && base[2] != base[1] && base[2] != base[0], "each has its own IDs, the first from host ID 0");
    CHECK(base[1] < 1 << 16 && base[2] < 1 << 16 && g_ntreg < 1 << 16, "the registration table does not grow with the pools' size");
    CHECK(g_tpool_n == 1 << 20, "every host ID is inside the pools");
    mtl_sub_begin(); for (int i = 0; i < 3; i++) write_image(&tp[i], 0.25f * (float)(i + 1)); sub_done();
    unsigned a = pixel(&t[0]), b = pixel(&t[1]), c = pixel(&t[2]);
    if (a != 64 || b != 128 || c != 191) fprintf(stderr, "full-size pools: image pixels %u, %u, %u\n", a, b, c);
    CHECK(a == 64 && b == 128 && c == 191, "the same ID writes each pool's own image as the pools are bound in turn");

    // The first pool outgrows its range while a submission that bound it is being replayed, and moves before the GPU has run that submission
    const int d3 = (int)MTLTextureType3D; __unsafe_unretained id<MTLBuffer> table = nil;
    REG(0, 7, 5); mtl_reg_tex_gone(base[0] + 7);
    os_unfair_lock_lock(&g_rmu); g_seen_done[(base[0] + 3) >> 5] |= 1u << 3; g_seen_typed[seen_sec(d3)][(base[0] + 3) >> 5] |= 1u << 3;
    g_seen_done[(base[0] + 11) >> 5] |= 1u << 11; g_seen_typed[seen_sec(d3)][(base[0] + 11) >> 5] |= 1u << 11; os_unfair_lock_unlock(&g_rmu);
    id<MTLSharedEvent> gate = [g_dev newSharedEvent]; CHECK(gate != nil, "gate event created"); if (!gate) return;
    pthread_mutex_lock(&g_sub_mu);   // as the replay's thread holds it for a submission
    os_unfair_lock_lock(&g_res_mu); [g_q4 waitForEvent:gate value:1]; os_unfair_lock_unlock(&g_res_mu);
    mtl_sub_begin(); write_image(&tp[0], 1.0f);
    os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureType3D, NVN_DPF_FLOAT, base[0], &table); os_unfair_lock_unlock(&g_rmu);
    id<MTLBuffer> kept = table; CHECK(kept != nil, "the pool has a table"); if (!kept) { gate.signaledValue = 1; pthread_mutex_unlock(&g_sub_mu); return; }
    const uint64_t *entry = (const uint64_t *)((const uint8_t *)kept.contents + DMSH_POOL_HEAD); const uint64_t view = entry[3];
    CHECK(view && view != entry[*(const uint32_t *)kept.contents], "the table holds the image");
    reg_args ra = {&tp[0], t}; pthread_t th; CHECK(!pthread_create(&th, NULL, reg_thread, &ra), "registering thread starts");
    usleep(20000);
    CHECK(nvn_dpool_base(&tp[0], 1) == base[0] && S.tex_base == base[0] && id_ser(3) == t[0].serial, "a pool does not move while a submission is replayed");
    write_image(NULL, 0.5f); uint64_t fence = mtl_sub_commit();
    pthread_mutex_unlock(&g_sub_mu); pthread_join(th, NULL);
    int moved = nvn_dpool_base(&tp[0], 1);
    CHECK(moved != base[0] && moved < 1 << 16, "a pool that another follows gets another range");
    CHECK(S.tex_base == moved && id_ser(3) == t[4].serial && id_ser(5000) == t[3].serial, "the queue that has the pool bound follows");
    CHECK(!g_treg[base[0] + 3].ok && !g_treg[base[0] + 7].ok, "the range it left is empty");
    CHECK(!pool_seen(base[0] + 11) && !pool_seen_t(base[0] + 11, d3), "read marks on unregistered slots in the old range are cleared on move");
    CHECK(pool_seen(moved + 3) && pool_seen_t(moved + 3, d3) && !g_treg[moved + 7].ok, "read marks go along, a registration without its memory pool does not");
    CHECK(g_treg[base[1] + 3].t.serial == t[1].serial && g_treg[base[2] + 3].t.serial == t[2].serial && !g_treg[base[1] + 5000 - 4096].ok, "the other pools keep theirs");
    CHECK(entry[3] == view, "the table that the waiting GPU work reads is unchanged");
    gate.signaledValue = 1; CHECK(mtl_wait(fence, 5000000000ull) && !mtl_last_commit_error(), "the submission completes");
    a = pixel(&t[0]); b = pixel(&t[4]); CHECK(a == 128 && b == 0, "it wrote the image registered when it was replayed");
    mtl_sub_begin(); write_image(NULL, 0.75f); sub_done();   // a list that binds no pool
    a = pixel(&t[0]); b = pixel(&t[4]); CHECK(a == 128 && b == 191, "the next one writes the image registered since");

    // A queue has the pool bound while another queue's state is the current one
    mtl_queue_activate(9001); mtl_sub_begin(); write_image(&tp[2], 0.5f); sub_done();
    mtl_queue_activate(9002); mtl_sub_begin(); sub_done();
    REG(2, 5000, 3);
    CHECK(nvn_dpool_base(&tp[2], 1) != base[2] && S.tex_base == 0, "another queue's binding stays");
    mtl_queue_activate(9001);
    CHECK(S.tex_base == nvn_dpool_base(&tp[2], 1) && id_ser(3) == t[2].serial && id_ser(5000) == t[3].serial, "the queue finds its pool at the new range");
    mtl_queue_forget(9001); mtl_queue_forget(9002); state_reset();

    // In place, no room, finalize and reuse
    int last = 0; for (int i = 0; i < 3; i++) { base[i] = nvn_dpool_base(&tp[i], 1); if (base[i] > base[last]) last = i; }
    REG(last, 30000, 5);
    CHECK(nvn_dpool_base(&tp[last], 1) == base[last] && g_treg[base[last] + 30000].t.serial == t[5].serial && g_treg[base[last] + 3].ok, "a pool that none follows grows in place");
    int other = (last + 1) % 3, third = (last + 2) % 3; REG(other, (1 << 20) - 1, 5);
    CHECK(nvn_dpool_base(&tp[other], 1) == base[other] && g_treg[base[other] + 3].ok, "an ID the table has no room for is dropped and the pool stays as it was");
    h_nvnTexturePoolFinalize(&tp[other]);
    CHECK(h_nvnTexturePoolGetSize(&tp[other]) == 0 && nvn_dpool_base(&tp[other], 1) == 0 && !g_treg[base[other] + 3].ok && g_treg[base[last] + 3].ok && g_treg[base[last] + 30000].ok && g_treg[base[third] + 3].ok, "finalizing one clears its own registrations only and resets its base");
    CHECK(h_nvnTexturePoolInitialize(&tp[other], NULL, 0, 1 << 20) && !g_treg[nvn_dpool_base(&tp[other], 1) + 3].ok, "its next lifetime starts empty");
    for (int i = 0; i < 3; i++) h_nvnTexturePoolFinalize(&tp[i]);
    CHECK(h_nvnTexturePoolInitialize(&tp[0], NULL, 0, moved + 32) && nvn_dpool_base(&tp[0], 1) == 0, "with every pool finalized the table is free again");
    REG(0, moved + 11, 0);
    CHECK(!pool_seen(moved + 11) && !pool_seen_t(moved + 11, d3), "a new pool registering an old pool's marked empty slot does not inherit its read marks");
    h_nvnTexturePoolFinalize(&tp[0]);
    CHECK(h_nvnTexturePoolInitialize(&tp[0], NULL, 0, 256) && nvn_dpool_base(&tp[0], 1) == 0, "a smaller pool reuses the freed range at base 0"); h_nvnTexturePoolFinalize(&tp[0]);
    #undef REG
    for (int i = 0; i < N; i++) mtl_tex_release(&t[i]);
    mtl_pool_del(mem); mtl_drain(); munmap(mem, N * STEP);
    free(g_tpb.ranges); g_tpb = saved_tpb; mtl_set_tex_pool_n(saved_tpool_n);
}

int main(void) { @autoreleasepool {
    alarm(30); mtl_init();
    // Before any texture registration (g_ntreg == 0, g_treg == NULL), pool_gpu must not dereference g_treg[0].
    mtl_sub_begin(); __unsafe_unretained id<MTLBuffer> empty_pb = nil;
    os_unfair_lock_lock(&g_rmu);
    uint64_t empty_a = pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &empty_pb);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error() && empty_a && empty_pb, "pool_gpu handles an empty texture registry (g_ntreg == 0)");
    NVNtexturePool tp[2]; NVNsamplerPool sp[2];
    for (int i = 0; i < 2; i++) { h_nvnTexturePoolInitialize(&tp[i], NULL, 0, 256); h_nvnSamplerPoolInitialize(&sp[i], NULL, 0, 256); }
    NVNcommandBuffer cb; h_nvnCommandBufferInitialize(&cb, NULL);
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindImage(&cb, NVN_SHADER_STAGE_COMPUTE, 0, 3);
    h_nvnCommandBufferBindTexture(&cb, NVN_SHADER_STAGE_FRAGMENT, 0, 5u << 20 | 3u);
    NVNseparateSamplerHandle sam = {.value = 5u << 20}; h_nvnCommandBufferBindSeparateSamplers(&cb, NVN_SHADER_STAGE_FRAGMENT, 0, 1, &sam);
    uint64_t deferred = 5u << 20 | 3u; h_nvnCommandBufferBindTexturesDeferred(&cb, NVN_SHADER_STAGE_VERTEX, 0, 1, &deferred);
    NVNcommandHandle h = h_nvnCommandBufferEndRecording(&cb); deferred = 6u << 20 | 4u;
    state_reset(); p_set_pool pt = {.pool = (dpool_t *)&tp[1]}, ps = {.pool = (dpool_t *)&sp[1]};
    state_op(OP_SET_TEX_POOL, &pt); state_op(OP_SET_SAMP_POOL, &ps); apply(h);
    CHECK(S.img[5][0] == 3 && S.tex[1][0] == (5u << 20 | 3u), "binding state retains hardware indices");
    CHECK((bound_img(5, 0) & 0xfffff) == 259 && bound_tex(1, 0) == (261u << 20 | 259u), "a list inherits the execution pools");
    CHECK(bound_tex(0, 0) == (262u << 20 | 260u), "deferred handles read their new value in the inherited pools");
    nvn_rbind samp = {.kind = NVN_RB_SAMP, .reg = 0}; CHECK(bind_sid(1, &samp) == 261, "separate samplers use the execution pool");
    samp = (nvn_rbind){.kind = NVN_RB_SAMPI, .reg = 5}; CHECK(bind_sid(1, &samp) == 261, "constant sampler IDs use the execution pool");
    pt.pool = (dpool_t *)&tp[0]; ps.pool = (dpool_t *)&sp[0]; state_op(OP_SET_TEX_POOL, &pt); state_op(OP_SET_SAMP_POOL, &ps);
    CHECK(bound_tex(1, 0) == (5u << 20 | 3u) && (bound_img(5, 0) & 0xfffff) == 3, "changing pools resolves existing bindings again");
    CHECK(bound_handle(0) == 0 && bound_handle(0x100000003ull) == 3, "zero remains unbound and the GPU ignores the upper handle word");
    uint8_t *images = mmap(NULL, 65536, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(images != MAP_FAILED, "distinct image storage allocated"); if (images == MAP_FAILED) return 1; memset(images, 0, 65536); mtl_pool_add(images, 65536);
    tex_t tex[2];
    for (int i = 0; i < 2; i++) { tex[i] = (tex_t){.magic = MAGIC('T','E','X',0), .serial = nvn_new_serial(), .mem = images + i * 16384, .off = i * 16384};
        tex[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_3D, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_IMAGE, .width = 4, .height = 4, .depth = 4, .levels = 1, .samples = 1};
        nvn_tex_layout(&tex[i].d, &tex[i].L); mtl_tex_init(&tex[i]); mtl_reg_image(3 + 256 * i, &tex[i], NULL); }
    NSError *error = nil; id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nstruct A { texture3d<float,access::write> t [[id(0)]]; };\nkernel void k(constant A&a [[buffer(0)]],constant float&v [[buffer(1)]]) { a.t.write(float4(v),uint3(0)); }" options:nil error:&error];
    CHECK(lib != nil, "image kernel compiles"); if (!lib) return 1;
    NvShader *sh = [NvShader new]; sh->stage = 5; strcpy(sh->key, "0123456789abcdef_b"); sh->fn = [lib newFunctionWithName:@"k"]; sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0]; sh->arg_len = sh->ae.encodedLength;
    char message[256]; CHECK(!nvn_refl_from_json(@{@"route":@"B", @"bindings":@[@{@"kind":@"img", @"reg":@0, @"arg_id":@0, @"msl_type":@"texture3d<float, access::write>"}]}, &sh->rf, message, sizeof message), "production image reflection converts");
    id<MTLComputePipelineState> pipeline = [g_dev newComputePipelineStateWithFunction:sh->fn error:&error]; CHECK(pipeline != nil, "image pipeline compiles"); if (!pipeline) return 1;
    NvProg *program = [NvProg new]; program->sh[5] = sh;
    id<MTLBuffer> values = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared]; ((float *)values.contents)[0] = 0.25f; ((float *)values.contents)[1] = 0.75f; res_add(values);
    mtl_sub_begin();
    for (int i = 0; i < 2; i++) { pt.pool = (dpool_t *)&tp[i]; state_op(OP_SET_TEX_POOL, &pt);
        image_prepare(program, 0x20); encode_args(nil, sh, 5, 0);
        id<MTL4ComputeCommandEncoder> en = dispatch_enc(); enc_c_pso(en, pipeline); CHECK(encode_args((id<MTLCommandEncoder>)en, sh, 5, 0), "production image binding encodes");
        enc_c_args(en, values.gpuAddress + 4 * i, 1); enc_c_dispatch(en, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1)); }
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "image dispatches complete");
    unsigned a = pixel(&tex[0]), b = pixel(&tex[1]);
    if (a != 64 || b != 191) fprintf(stderr, "image pixels: %u, %u\n", a, b);
    CHECK(a == 64 && b == 191, "the same image slot writes distinct 3D images after a pool change");
    sampler_zero(sp, (uint32_t *)(images + 32768));
    texture_zero(tp, sp, (uint32_t *)(images + 36864));
    sampler_lifetime(&sp[0]);
    many_pools(&tex[0]);
    g_wprog = program; g_wsh = sh; g_wpipe = pipeline; full_size_pools();
    full_size_pool(&tex[0]);
    mtl_pool_del(images); h_nvnCommandBufferFinalize(&cb); printf("t_descriptor_pools: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
