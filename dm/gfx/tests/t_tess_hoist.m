// Tessellation run hoisting (nvn_tess.inc tess_hoist_draw): consecutive patch draws on the same render target
// (separated by state ops and redundant same-target OP_SET_RT) batch their vertex captures into one 1x1 render pass
// and their hull + expansion dispatches into one compute encoder, then rasterize inline inside one uninterrupted
// render pass; barriers split runs cleanly and pixel output matches DM_NVN_TESS_HOIST=0 bit-for-bit.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define EXPECT(name, want, got) do { \
    uint64_t w_ = (uint64_t)(want), g_ = (uint64_t)(got); checks++; \
    if (w_ != g_) { fprintf(stderr, "FAIL %-55s want=%llu got=%llu\n", name, (unsigned long long)w_, (unsigned long long)g_); failed++; } \
} while (0)

static void finish(void) {
    EXPECT("submission completed", 1, mtl_wait(mtl_sub_commit(), 5000000000ull));
    EXPECT("GPU error", 0, mtl_last_commit_error());
}

static NvShader *mk_shader(id<MTLLibrary> lib, NSString *name, int stage) {
    NvShader *s = [NvShader new];
    s->stage = stage;
    s->fn = [lib newFunctionWithName:name];
    static uint64_t id_seq = 0x7100000000000000ull;
    snprintf(s->key, sizeof s->key, "%016llx_b", (unsigned long long)++id_seq);
    if (!s->fn) { fprintf(stderr, "missing shader %s\n", name.UTF8String); abort(); }
    return s;
}

static NSString *const k_src =
    @"#include <metal_stdlib>\n"
     "using namespace metal;\n"
     "struct Cap { device float *dst; uint pad0, pad1; uint4 info; };\n"
     "struct TexArgs { texture2d<float> tex [[id(0)]]; };\n"
     "vertex void vs_cap(uint v [[vertex_id]], uint i [[instance_id]], constant Cap& c [[buffer(13)]]) {\n"
     "    uint n = v - c.info.x, inst = i - c.info.z;\n"
     "    device float *p = c.dst + (inst * c.info.y + n) * 144u;\n"
     "    p[0] = float(v); p[1] = float(i); p[2] = 0.0f; p[3] = 1.0f;\n"
     "}\n"
     "vertex void vs_cap_tex(uint v [[vertex_id]], uint i [[instance_id]], constant TexArgs& a [[buffer(0)]], constant Cap& c [[buffer(13)]]) {\n"
     "    uint n = v - c.info.x, inst = i - c.info.z;\n"
     "    device float *p = c.dst + (inst * c.info.y + n) * 144u;\n"
     "    float4 s = a.tex.read(uint2(0, 0));\n"
     "    p[0] = float(v); p[1] = s.g; p[2] = 0.0f; p[3] = 1.0f;\n"
     "}\n"
     "vertex float4 vs_unused(uint v [[vertex_id]]) { return float4(0, 0, 0, 1); }\n"
     // Minimal hull kernel matching nvn_tess.inc slots 24..29: writes 1x1 quad factors and stores patch origin in patch_out[p*32]
     "kernel void hs_main(\n"
     "    device const uint *cpi [[buffer(24)]],\n"
     "    device const float *cap [[buffer(25)]],\n"
     "    device half *lev [[buffer(26)]],\n"
     "    device float4 *pout [[buffer(27)]],\n"
     "    device float4 *cpout [[buffer(28)]],\n"
     "    constant uint *par [[buffer(29)]],\n"
     "    uint p [[threadgroup_position_in_grid]], uint t [[thread_index_in_threadgroup]])\n"
     "{\n"
     "    if (t != 0u) return;\n"
     "    uint cidx = cpi[p];\n"
     "    float v = cap[cidx * 144u];\n"
     "    float inst = cap[cidx * 144u + 1u];\n"
     "    // Place each tile in a 4x4 grid across NDC [-1, 1]^2 based on vertex id v (0..15)\n"
     "    uint tile = uint(v) & 15u;\n"
     "    float gx = float(tile & 3u) * 0.5f - 1.0f;\n"
     "    float gy = float(tile >> 2) * 0.5f - 1.0f;\n"
     "    pout[p * 32u] = float4(gx, gy, (v + 1.0f) / 16.0f, (inst + 1.0f) / 4.0f);\n"
     "    cpout[p * 33u] = float4(0.5f, 0.5f, 0.25f, 1.0f);\n"
     "    device half *L = lev + p * 6u;\n"
     "    L[0] = half(1.0f); L[1] = half(1.0f); L[2] = half(1.0f); L[3] = half(1.0f); L[4] = half(1.0f); L[5] = half(1.0f);\n"
     "}\n"
     "kernel void hs_main_tex(\n"
     "    constant TexArgs& a [[buffer(0)]],\n"
     "    device const uint *cpi [[buffer(24)]],\n"
     "    device const float *cap [[buffer(25)]],\n"
     "    device half *lev [[buffer(26)]],\n"
     "    device float4 *pout [[buffer(27)]],\n"
     "    device float4 *cpout [[buffer(28)]],\n"
     "    constant uint *par [[buffer(29)]],\n"
     "    uint p [[threadgroup_position_in_grid]], uint t [[thread_index_in_threadgroup]])\n"
     "{\n"
     "    if (t != 0u) return;\n"
     "    uint cidx = cpi[p];\n"
     "    float v = cap[cidx * 144u];\n"
     "    float g = cap[cidx * 144u + 1u];\n"
     "    float b = a.tex.read(uint2(0, 0)).b;\n"
     "    uint tile = uint(v) & 15u;\n"
     "    float gx = float(tile & 3u) * 0.5f - 1.0f;\n"
     "    float gy = float(tile >> 2) * 0.5f - 1.0f;\n"
     "    pout[p * 32u] = float4(gx, gy, (v + 1.0f) / 16.0f, g);\n"
     "    cpout[p * 33u] = float4(0.5f, 0.5f, b, 1.0f);\n"
     "    device half *L = lev + p * 6u;\n"
     "    L[0] = half(1.0f); L[1] = half(1.0f); L[2] = half(1.0f); L[3] = half(1.0f); L[4] = half(1.0f); L[5] = half(1.0f);\n"
     "}\n"
     "struct DsOut { float4 pos [[position]]; float4 col; };\n"
     // Minimal domain vertex shader matching nvn_tess.inc slots 14 (g_out) and 15 (g_par + 16)
     "vertex DsOut ds_main(uint vid [[vertex_id]], device const uchar *buf [[buffer(14)]], constant uint4 *info [[buffer(15)]]) {\n"
     "    uint patch_off = info[0].z, list_off = info[1].y;\n"
     "    device const uint *list = reinterpret_cast<device const uint *>(buf + list_off);\n"
     "    device const float4 *pout = reinterpret_cast<device const float4 *>(buf + patch_off);\n"
     "    device const float4 *cpout = reinterpret_cast<device const float4 *>(buf);\n"
     "    uint e = list[vid / 6u];\n"
     "    uint p = e >> 12;\n"
     "    uint k = vid % 6u;\n"
     "    float2 uv = k == 0u ? float2(0, 0) : k == 1u ? float2(1, 0) : k == 2u ? float2(1, 1)\n"
     "              : k == 3u ? float2(0, 0) : k == 4u ? float2(1, 1) : float2(0, 1);\n"
     "    float4 org = pout[p * 32u];\n"
     "    float blue = cpout[p * 33u].z;\n"
     "    DsOut o;\n"
     "    o.pos = float4(org.x + uv.x * 0.5f, org.y + uv.y * 0.5f, 0.0f, 1.0f);\n"
     "    o.col = float4(org.z, org.w, blue, 1.0f);\n"
     "    return o;\n"
     "}\n"
     "fragment float4 fs_main(DsOut in [[stage_in]]) { return in.col; }\n";

static void run_scene(id<MTLLibrary> lib, int hoist_expected, uint8_t *out_px, uint64_t *out_passes, uint64_t *out_hoisted, uint64_t *out_runs) {
    enum { W = 32, H = 32, MEM = 1 << 20 };
    uint8_t *mem = NULL; if (posix_memalign((void **)&mem, getpagesize(), MEM)) abort();
    memset(mem, 0, MEM);
    mtl_pool_add(mem, MEM);

    // 4-element 16-bit index buffer for indexed tessellation draws (tiles 4, 5, 6, 7)
    uint16_t *ib = (uint16_t *)(mem + 0x10000);
    ib[0] = 4; ib[1] = 5; ib[2] = 6; ib[3] = 7;

    tex_t target = {0};
    target.magic = MAGIC('T', 'E', 'X', 0);
    target.serial = 90001 + (uint64_t)hoist_expected;
    target.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .width = W, .height = H, .depth = 1, .levels = 1, .samples = 1, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE};

    NvShader *vs = mk_shader(lib, @"vs_unused", 0); vs->geo_fn = [lib newFunctionWithName:@"vs_cap"];
    NvShader *hs = mk_shader(lib, @"hs_main", 3);   hs->tess_ok = 1; hs->tess_out_cp = 1; hs->tess_in_bytes = 0; hs->tess_md = 0; hs->tess_mask = 0xf;
    NvShader *ds = mk_shader(lib, @"ds_main", 4);   ds->tess_ok = 1; ds->tess_md = 0; ds->tess_mask = 0xf;
    NvShader *fs = mk_shader(lib, @"fs_main", 1);

    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs; pr->sh[3] = hs; pr->sh[4] = ds; pr->stages = 0x1b;
    prog_t pc = {.serial = 91001 + (uint64_t)hoist_expected};
    serial_put(pc.serial, pr);

    // Record command stream:
    //   clear -> 4 consecutive tess draws (2 arrays + redundant same-target OP_SET_RT + 2 indexed) -> OP_BARRIER -> 2 consecutive tess draws
    uint8_t *cmd = mem; size_t used = 0;
    #define EMIT(OP, VAL) do { size_t z_ = (8 + sizeof(VAL) + 7) & ~(size_t)7; op_hdr h_ = {(OP), (uint32_t)z_}; memcpy(cmd + used, &h_, 8); memcpy(cmd + used + 8, &(VAL), sizeof(VAL)); used += z_; } while (0)

    p_set_rt rt = {.n = 1, .color = {&target}}; EMIT(OP_SET_RT, rt);
    p_viewports vp = {.n = 1}; vp.v[0][2] = W; vp.v[0][3] = H; EMIT(OP_VIEWPORTS, vp);
    p_scissor sc = {0, 0, W, H}; EMIT(OP_SCISSOR, sc);
    p_clear_color cc = {.index = 0, .mask = 15, .rgba = {0, 0, 0, 1}}; EMIT(OP_CLEAR_COLOR, cc);
    p_bind_program bp = {.prog = &pc, .stages = 0x1f}; EMIT(OP_BIND_PROGRAM, bp);
    p_patch_size ps = {.n = 1}; EMIT(OP_PATCH_SIZE, ps);

    // Run 1: 4 consecutive draws (tiles 0..7) with a redundant OP_SET_RT in the middle
    p_draw d0 = {.prim = 14, .first = 0, .count = 2, .instances = 1, .base_instance = 0}; EMIT(OP_DRAW, d0);
    p_draw d1 = {.prim = 14, .first = 2, .count = 2, .instances = 1, .base_instance = 1}; EMIT(OP_DRAW, d1);
    EMIT(OP_SET_RT, rt);   // redundant same-target SetRenderTargets must NOT split the run
    p_draw_idx d2 = {.prim = 14, .itype = 1, .count = 2, .instances = 1, .base_vertex = 0, .base_instance = 2, .ibuf = (uint64_t)ib}; EMIT(OP_DRAW_IDX, d2);
    p_draw_idx d3 = {.prim = 14, .itype = 1, .count = 2, .instances = 1, .base_vertex = 0, .base_instance = 3, .ibuf = (uint64_t)(ib + 2)}; EMIT(OP_DRAW_IDX, d3);

    // Barrier splits Run 1 and Run 2
    int32_t bar = NVN_BARRIER_ORDER_PRIMITIVES_BIT; EMIT(OP_BARRIER, bar);

    // Run 2: 2 consecutive draws (tiles 8..11)
    p_draw d4 = {.prim = 14, .first = 8, .count = 2, .instances = 1, .base_instance = 0}; EMIT(OP_DRAW, d4);
    p_draw d5 = {.prim = 14, .first = 10, .count = 2, .instances = 1, .base_instance = 1}; EMIT(OP_DRAW, d5);

    op_hdr end = {OP_END, 8}; memcpy(cmd + used, &end, 8);
    #undef EMIT

    uint64_t p0 = g_stat_pass, h0 = g_tess_hoisted, r0 = g_tess_hoist_runs;
    state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_begin();
    mtl_exec(cmd);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:W * H * 4 options:MTLResourceStorageModeShared];
    if (!rb) abort();
    res_add(rb);
    [blit() copyFromTexture:tex_mtl(&target) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * H * 4];
    finish();
    memcpy(out_px, rb.contents, W * H * 4);
    *out_passes = g_stat_pass - p0;
    *out_hoisted = g_tess_hoisted - h0;
    *out_runs = g_tess_hoist_runs - r0;

    res_remove(rb);
    mtl_tex_release(&target);
    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
}

static tex_t mk_tex2d(NVNformat fmt, int w, int h, void *mem) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial(), .mem = mem};
    t.off = (int64_t)t.serial << 20;
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}

static void fill_tex4x4(const tex_t *t, uint32_t rgba_word) {
    id<MTLBuffer> st = [g_dev newBufferWithLength:4 * 4 * 4 options:MTLResourceStorageModeShared];
    if (!st) abort();
    res_add(st);
    uint32_t *w = (uint32_t *)st.contents;
    for (int i = 0; i < 16; i++) w[i] = rgba_word;
    mtl_sub_begin();
    enc_b_copy_buffer_texture(blit(), st, 0, 16, 64, MTLSizeMake(4, 4, 1), tex_mtl(t), 0, 0, MTLOriginMake(0, 0, 0));
    finish();
    res_remove(st);
}

// Lazy uncompressed aliases first bound on draw two (one sampled in vertex capture, one in hull compute):
// tess_hoist_draw must sync both before Phase 1 / Phase 2 while keeping all 4 draws in Run 1 batched.
static void run_lazy_alias_scene(id<MTLLibrary> lib, int on) {
    enum { W = 32, H = 32, MEM = 1 << 20 };
    uint8_t *mem = NULL; if (posix_memalign((void **)&mem, getpagesize(), MEM)) abort();
    memset(mem, 0, MEM);
    mtl_pool_add(mem, MEM);

    uint16_t *ib = (uint16_t *)(mem + 0x10000);
    ib[0] = 4; ib[1] = 5; ib[2] = 6; ib[3] = 7;

    static uint8_t s_plain_vs[4096], s_alias_vs[4096], s_plain_hs[4096], s_alias_hs[4096];
    tex_t plain_vs = mk_tex2d(NVN_FORMAT_RGBA8, 4, 4, s_plain_vs);
    tex_t writer_vs = mk_tex2d(NVN_FORMAT_R32UI, 4, 4, s_alias_vs);
    tex_t alias_vs = mk_tex2d(NVN_FORMAT_RGBA8, 4, 4, s_alias_vs);
    tex_t plain_hs = mk_tex2d(NVN_FORMAT_RGBA8, 4, 4, s_plain_hs);
    tex_t writer_hs = mk_tex2d(NVN_FORMAT_R32UI, 4, 4, s_alias_hs);
    tex_t alias_hs = mk_tex2d(NVN_FORMAT_RGBA8, 4, 4, s_alias_hs);

    mtl_tex_init(&plain_vs); mtl_tex_init(&writer_vs); mtl_tex_init(&alias_vs);
    mtl_tex_init(&plain_hs); mtl_tex_init(&writer_hs); mtl_tex_init(&alias_hs);
    mtl_reg_tex(101, &plain_vs, NULL); mtl_reg_tex(102, &writer_vs, NULL); mtl_reg_tex(103, &alias_vs, NULL);
    mtl_reg_tex(104, &plain_hs, NULL); mtl_reg_tex(105, &writer_hs, NULL); mtl_reg_tex(106, &alias_hs, NULL);

    // Draw 0 reads plain textures (green=64, blue=64).
    // Aliases start with stale green=191 / blue=191; writers receive updated green=128 / blue=128 via lazy ua_note_write.
    fill_tex4x4(&plain_vs, 0xff004000u);   // RGBA8 (0, 64, 0, 255)
    fill_tex4x4(&alias_vs, 0xff00bf00u);   // stale (0, 191, 0, 255)
    fill_tex4x4(&plain_hs, 0xff400000u);   // RGBA8 (0, 0, 64, 255)
    fill_tex4x4(&alias_hs, 0xffbf0000u);   // stale (0, 0, 191, 255)

    fill_tex4x4(&writer_vs, 0xff008000u);  // updated (0, 128, 0, 255)
    fill_tex4x4(&writer_hs, 0xff800000u);  // updated (0, 0, 128, 255)

    tex_t target = {0};
    target.magic = MAGIC('T', 'E', 'X', 0);
    target.serial = nvn_new_serial();
    target.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .width = W, .height = H, .depth = 1, .levels = 1, .samples = 1, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE};

    NvShader *vs = mk_shader(lib, @"vs_unused", 0);
    vs->geo_fn = [lib newFunctionWithName:@"vs_cap_tex"];
    vs->ae = [vs->geo_fn newArgumentEncoderWithBufferIndex:0]; vs->arg_len = vs->ae.encodedLength;
    vs->rf.abi = 0; vs->rf.nb = 1; vs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 0, .aid = 0};

    NvShader *hs = mk_shader(lib, @"hs_main_tex", 3);
    hs->tess_ok = 1; hs->tess_out_cp = 1; hs->tess_in_bytes = 0; hs->tess_md = 0; hs->tess_mask = 0xf;
    hs->ae = [hs->fn newArgumentEncoderWithBufferIndex:0]; hs->arg_len = hs->ae.encodedLength;
    hs->rf.abi = 0; hs->rf.nb = 1; hs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 0, .aid = 0};

    NvShader *ds = mk_shader(lib, @"ds_main", 4); ds->tess_ok = 1; ds->tess_md = 0; ds->tess_mask = 0xf;
    NvShader *fs = mk_shader(lib, @"fs_main", 1);

    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs; pr->sh[3] = hs; pr->sh[4] = ds; pr->stages = 0x1b;
    prog_t pc = {.serial = nvn_new_serial()};
    serial_put(pc.serial, pr);

    uint8_t *cmd = mem; size_t used = 0;
    #define EMIT(OP, VAL) do { size_t z_ = (8 + sizeof(VAL) + 7) & ~(size_t)7; op_hdr h_ = {(OP), (uint32_t)z_}; memcpy(cmd + used, &h_, 8); memcpy(cmd + used + 8, &(VAL), sizeof(VAL)); used += z_; } while (0)

    p_set_rt rt = {.n = 1, .color = {&target}}; EMIT(OP_SET_RT, rt);
    p_viewports vp = {.n = 1}; vp.v[0][2] = W; vp.v[0][3] = H; EMIT(OP_VIEWPORTS, vp);
    p_scissor sc = {0, 0, W, H}; EMIT(OP_SCISSOR, sc);
    p_clear_color cc = {.index = 0, .mask = 15, .rgba = {0, 0, 0, 1}}; EMIT(OP_CLEAR_COLOR, cc);
    p_bind_program bp = {.prog = &pc, .stages = 0x1f}; EMIT(OP_BIND_PROGRAM, bp);
    p_patch_size ps = {.n = 1}; EMIT(OP_PATCH_SIZE, ps);

    // Draw 0 binds the plain textures (neither lazy alias is bound yet).
    p_bind_tex1 bvs0 = {.stage = 0, .slot = 0, .h = 101}; EMIT(OP_BIND_TEX1, bvs0);
    p_bind_tex1 bhs0 = {.stage = 3, .slot = 0, .h = 104}; EMIT(OP_BIND_TEX1, bhs0);
    p_draw d0 = {.prim = 14, .first = 0, .count = 2, .instances = 1, .base_instance = 0}; EMIT(OP_DRAW, d0);

    // Draw 1..3 bind the lazy aliases (still inside Run 1 with no barrier).
    p_bind_tex1 bvs1 = {.stage = 0, .slot = 0, .h = 103}; EMIT(OP_BIND_TEX1, bvs1);
    p_bind_tex1 bhs1 = {.stage = 3, .slot = 0, .h = 106}; EMIT(OP_BIND_TEX1, bhs1);
    p_draw d1 = {.prim = 14, .first = 2, .count = 2, .instances = 1, .base_instance = 1}; EMIT(OP_DRAW, d1);
    EMIT(OP_SET_RT, rt);
    p_draw_idx d2 = {.prim = 14, .itype = 1, .count = 2, .instances = 1, .base_vertex = 0, .base_instance = 2, .ibuf = (uint64_t)ib}; EMIT(OP_DRAW_IDX, d2);
    p_draw_idx d3 = {.prim = 14, .itype = 1, .count = 2, .instances = 1, .base_vertex = 0, .base_instance = 3, .ibuf = (uint64_t)(ib + 2)}; EMIT(OP_DRAW_IDX, d3);

    int32_t bar = NVN_BARRIER_ORDER_PRIMITIVES_BIT; EMIT(OP_BARRIER, bar);
    p_draw d4 = {.prim = 14, .first = 8, .count = 2, .instances = 1, .base_instance = 0}; EMIT(OP_DRAW, d4);
    p_draw d5 = {.prim = 14, .first = 10, .count = 2, .instances = 1, .base_instance = 1}; EMIT(OP_DRAW, d5);

    op_hdr end = {OP_END, 8}; memcpy(cmd + used, &end, 8);
    #undef EMIT

    uint64_t p0 = g_stat_pass, h0 = g_tess_hoisted, r0 = g_tess_hoist_runs, u0 = atomic_load(&g_ua_copies);
    state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_begin();
    // Mark both writers dirty lazily right before replay (0 eager copies).
    ua_note_write(&writer_vs, tex_mtl(&writer_vs), 0, 0);
    ua_note_write(&writer_hs, tex_mtl(&writer_hs), 0, 0);
    EXPECT("lazy alias: 0 eager copies before replay", u0, atomic_load(&g_ua_copies));
    mtl_exec(cmd);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:W * H * 4 options:MTLResourceStorageModeShared];
    if (!rb) abort();
    res_add(rb);
    [blit() copyFromTexture:tex_mtl(&target) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * H * 4];
    finish();

    uint64_t passes = g_stat_pass - p0, hoisted = g_tess_hoisted - h0, runs = g_tess_hoist_runs - r0;
    uint64_t ua_copies = atomic_load(&g_ua_copies) - u0;
    EXPECT("lazy alias: both VS and HS aliases synced once each", 2, ua_copies);
    if (on) {
        EXPECT("lazy alias: 4 draws still hoisted across 2 runs", 4, hoisted);
        EXPECT("lazy alias: 2 hoisted runs", 2, runs);
        EXPECT("lazy alias: render passes stay <= 3", 1, passes <= 3);
    } else {
        EXPECT("lazy alias (hoist=0): 0 hoisted draws", 0, hoisted);
        EXPECT("lazy alias (hoist=0): 6+ render passes", 1, passes >= 6);
    }

    const uint8_t *px = (const uint8_t *)rb.contents;
    int tile_ok = 0;
    for (int t = 0; t < 16; t++) {
        int tx = (t & 3) * 8 + 4;
        int ty = 31 - ((t >> 2) * 8 + 4);
        const uint8_t *p = px + (ty * 32 + tx) * 4;
        if (t < 12) {
            int want_r = (int)lroundf(((float)(t + 1) / 16.0f) * 255.0f);
            int want_gb = t < 2 ? 64 : 128;
            int ok = abs((int)p[0] - want_r) <= 1 && abs((int)p[1] - want_gb) <= 1 && abs((int)p[2] - want_gb) <= 1 && p[3] == 255;
            if (ok) tile_ok++;
            else fprintf(stderr, "lazy alias tile %d (%d,%d): got (%u,%u,%u,%u) want (%d,%d,%d,255)\n", t, tx, ty, p[0], p[1], p[2], p[3], want_r, want_gb, want_gb);
        } else {
            int ok = p[0] == 0 && p[1] == 0 && p[2] == 0 && p[3] == 255;
            if (ok) tile_ok++;
            else fprintf(stderr, "lazy alias empty tile %d (%d,%d): got (%u,%u,%u,%u) want (0,0,0,255)\n", t, tx, ty, p[0], p[1], p[2], p[3]);
        }
    }
    EXPECT("lazy alias: all 16 tiles match exact expected pixels", 16, tile_ok);

    res_remove(rb);
    mtl_tex_release(&target);
    mtl_tex_release(&plain_vs); mtl_tex_release(&writer_vs); mtl_tex_release(&alias_vs);
    mtl_tex_release(&plain_hs); mtl_tex_release(&writer_hs); mtl_tex_release(&alias_hs);
    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
}

// A texture first used by a vertex capture while a GPU copy into its storage is still pending in the same command buffer: resolving it for the capture's arguments waits for that copy
// (tex_cpu_content -> gpu_read_wait), which commits the command buffer under the open capture pass. The capture must be encoded again in a new pass, never on the ended one, and every
// draw must read the copied texels. in_run 0: every draw has its own copy just before it, so every capture's pass is ended. in_run 1: the copies come first and the draws follow each
// other (one capture pass with DM_NVN_TESS_HOIST=1); draw 0's texture has no copy, so draw 1's arguments end a pass that already holds draw 0's capture.
static void run_pending_copy_scene(id<MTLLibrary> lib, int in_run) {
    enum { W = 32, H = 32, MEM = 1 << 20, N = 3 };
    uint8_t *mem = NULL; if (posix_memalign((void **)&mem, getpagesize(), MEM)) abort();
    memset(mem, 0, MEM);
    mtl_pool_add(mem, MEM);
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = mem, .size = MEM};

    // One 4x4 BC1 texture per draw. Its storage starts as solid red; the submission copies solid green (565: 0x07e0) over it before the draws
    static const uint8_t red[8] = {0x00, 0xf8, 0x00, 0xf8}, green[8] = {0xe0, 0x07, 0xe0, 0x07};
    uint8_t *src = mem + 0x20000;
    memcpy(src, green, 8);
    tex_t tx[N];
    for (int i = 0; i < N; i++) {
        tx[i] = mk_tex2d(NVN_FORMAT_RGB_DXT1, 4, 4, mem + 0x30000 + i * 0x10000);
        tx[i].pool = &pool; tx[i].off = (uint8_t *)tx[i].mem - mem;
        memcpy(tx[i].mem, red, 8);
        mtl_tex_init(&tx[i]); mtl_reg_tex(111 + i, &tx[i], NULL);
    }

    tex_t target = {0};
    target.magic = MAGIC('T', 'E', 'X', 0);
    target.serial = nvn_new_serial();
    target.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .width = W, .height = H, .depth = 1, .levels = 1, .samples = 1, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE};

    NvShader *vs = mk_shader(lib, @"vs_unused", 0);
    vs->geo_fn = [lib newFunctionWithName:@"vs_cap_tex"];
    vs->ae = [vs->geo_fn newArgumentEncoderWithBufferIndex:0]; vs->arg_len = vs->ae.encodedLength;
    vs->rf.abi = 0; vs->rf.nb = 1; vs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 0, .aid = 0};
    NvShader *hs = mk_shader(lib, @"hs_main", 3); hs->tess_ok = 1; hs->tess_out_cp = 1; hs->tess_in_bytes = 0; hs->tess_md = 0; hs->tess_mask = 0xf;
    NvShader *ds = mk_shader(lib, @"ds_main", 4); ds->tess_ok = 1; ds->tess_md = 0; ds->tess_mask = 0xf;
    NvShader *fs = mk_shader(lib, @"fs_main", 1);
    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs; pr->sh[3] = hs; pr->sh[4] = ds; pr->stages = 0x1b;
    prog_t pc = {.serial = nvn_new_serial()};
    serial_put(pc.serial, pr);

    uint8_t *cmd = mem; size_t used = 0;
    #define EMIT(OP, VAL) do { size_t z_ = (8 + sizeof(VAL) + 7) & ~(size_t)7; op_hdr h_ = {(OP), (uint32_t)z_}; memcpy(cmd + used, &h_, 8); memcpy(cmd + used + 8, &(VAL), sizeof(VAL)); used += z_; } while (0)
    p_set_rt rt = {.n = 1, .color = {&target}}; EMIT(OP_SET_RT, rt);
    p_viewports vp = {.n = 1}; vp.v[0][2] = W; vp.v[0][3] = H; EMIT(OP_VIEWPORTS, vp);
    p_scissor sc = {0, 0, W, H}; EMIT(OP_SCISSOR, sc);
    p_clear_color cc = {.index = 0, .mask = 15, .rgba = {0, 0, 0, 1}}; EMIT(OP_CLEAR_COLOR, cc);
    p_bind_program bp = {.prog = &pc, .stages = 0x1f}; EMIT(OP_BIND_PROGRAM, bp);
    p_patch_size ps = {.n = 1}; EMIT(OP_PATCH_SIZE, ps);
    struct { uint64_t s, d, n; } copy[N];
    for (int i = 0; i < N; i++) copy[i] = (typeof(copy[0])){(uint64_t)(uintptr_t)src, (uint64_t)(uintptr_t)tx[i].mem, 8};
    if (in_run) for (int i = 1; i < N; i++) EMIT(OP_COPY_B2B, copy[i]);
    for (int i = 0; i < N; i++) {
        if (!in_run) EMIT(OP_COPY_B2B, copy[i]);
        p_bind_tex1 bt = {.stage = 0, .slot = 0, .h = 111 + i}; EMIT(OP_BIND_TEX1, bt);
        p_draw d = {.prim = 14, .first = i * 2, .count = 2, .instances = 1}; EMIT(OP_DRAW, d);
    }
    op_hdr end = {OP_END, 8}; memcpy(cmd + used, &end, 8);
    #undef EMIT

    state_reset(); memset(&R, 0, sizeof R);
    uint64_t w0 = atomic_load(&g_read_v), h0 = g_tess_hoisted;
    mtl_sub_begin();
    mtl_exec(cmd);
    uint64_t waits = atomic_load(&g_read_v) - w0;   // without hoisting, a run's third draw may wait once more
    EXPECT("pending copy: the GPU was waited for while a capture's texture was bound", 1, in_run ? waits >= 1 && waits < N : waits == N);
    EXPECT("pending copy: draws hoisted into the first one's capture pass", in_run && tess_hoist_on() ? N - 1 : 0, g_tess_hoisted - h0);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:W * H * 4 options:MTLResourceStorageModeShared];
    if (!rb) abort();
    res_add(rb);
    [blit() copyFromTexture:tex_mtl(&target) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * H * 4];
    finish();

    const uint8_t *px = (const uint8_t *)rb.contents;
    int tile_ok = 0;
    for (int t = 0; t < 16; t++) {
        const uint8_t *p = px + ((31 - ((t >> 2) * 8 + 4)) * W + (t & 3) * 8 + 4) * 4;
        // hs_main turns the green g that vs_cap_tex captured into (g + 1) / 4: 0.5 from the copied green, 0.25 from the red the storage held before
        int want_r = t < N * 2 ? (int)lroundf((float)(t + 1) / 16.0f * 255.0f) : 0, want_g = t >= N * 2 ? 0 : in_run && t < 2 ? 64 : 128;
        if (abs((int)p[0] - want_r) <= 1 && abs((int)p[1] - want_g) <= 1) tile_ok++;
        else fprintf(stderr, "pending copy (in_run=%d) tile %d: got (%u,%u,%u,%u) want (%d,%d,..)\n", in_run, t, p[0], p[1], p[2], p[3], want_r, want_g);
    }
    EXPECT("pending copy: all 16 tiles match", 16, tile_ok);

    res_remove(rb);
    mtl_tex_release(&target);
    for (int i = 0; i < N; i++) { mtl_reg_tex(111 + i, NULL, NULL); mtl_tex_release(&tx[i]); }
    mtl_alias_drop_pool(&pool);
    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *e = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:k_src options:nil error:&e];
    if (!lib) { fprintf(stderr, "library compile error: %s\n", e.localizedDescription.UTF8String); return 1; }

    int on = tess_hoist_on();
    uint8_t px[32 * 32 * 4];
    uint64_t passes = 0, hoisted = 0, runs = 0;
    run_scene(lib, on, px, &passes, &hoisted, &runs);

    if (on) {
        // Run 1 batches 4 draws (3 hoisted), Run 2 batches 2 draws (1 hoisted) -> 4 hoisted in 2 runs.
        EXPECT("hoisted draw count (3 + 1 across 2 runs)", 4, hoisted);
        EXPECT("hoisted run count (split by barrier)", 2, runs);
        // Only 2 scene render passes (plus the clear landed before Run 1), NOT 6 separate passes!
        EXPECT("render passes reduced by hoisting (<= 3)", 1, passes <= 3);
    } else {
        EXPECT("hoist disabled: 0 hoisted draws", 0, hoisted);
        EXPECT("hoist disabled: 0 hoisted runs", 0, runs);
        EXPECT("hoist disabled: 6+ render passes", 1, passes >= 6);
    }

    // Verify all 12 drawn tiles (tiles 0..11) have exact expected R and G channels, and untouched tiles 12..15 stay black.
    int tile_ok = 0;
    for (int t = 0; t < 16; t++) {
        int tx = (t & 3) * 8 + 4;
        // Metal viewport flips Y (NDC y=-1 is bottom = row H-1)
        int ty = 31 - ((t >> 2) * 8 + 4);
        const uint8_t *p = px + (ty * 32 + tx) * 4;
        if (t < 12) {
            int want_r = (int)lroundf(((float)(t + 1) / 16.0f) * 255.0f);
            int inst = (t < 2) ? 0 : (t < 4) ? 1 : (t < 6) ? 2 : (t < 8) ? 3 : (t < 10) ? 0 : 1;
            int want_g = (int)lroundf(((float)(inst + 1) / 4.0f) * 255.0f);
            int ok = abs((int)p[0] - want_r) <= 1 && abs((int)p[1] - want_g) <= 1 && abs((int)p[2] - 64) <= 1 && p[3] == 255;
            if (ok) tile_ok++;
            else fprintf(stderr, "tile %d (%d,%d): got (%u,%u,%u,%u) want (%d,%d,64,255)\n", t, tx, ty, p[0], p[1], p[2], p[3], want_r, want_g);
        } else {
            int ok = p[0] == 0 && p[1] == 0 && p[2] == 0 && p[3] == 255;
            if (ok) tile_ok++;
            else fprintf(stderr, "empty tile %d (%d,%d): got (%u,%u,%u,%u) want (0,0,0,255)\n", t, tx, ty, p[0], p[1], p[2], p[3]);
        }
    }
    EXPECT("all 16 tiles match exact expected pixels", 16, tile_ok);

    run_lazy_alias_scene(lib, on);
    run_pending_copy_scene(lib, 0);
    run_pending_copy_scene(lib, 1);

    printf("t_tess_hoist (hoist=%d): passes=%llu hoisted=%llu runs=%llu: %d checks, %d failed\n",
           on, (unsigned long long)passes, (unsigned long long)hoisted, (unsigned long long)runs, checks, failed);
    return failed != 0;
} }
