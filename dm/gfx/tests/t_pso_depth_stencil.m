// #702: real pass setup, pipeline lookup and literal GPU plane readback, without game files.
#include "../nvn/nvn_mtl.m"
#include "../nvn/nvn_pso_ds.h"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static void keys(void) {
    // Expected tuples are literal API formats, independent of the normalizer.
    const uint32_t cases[][4] = {
        {0, 0, 0, 0}, {250, 0, 250, 0}, {252, 0, 252, 0}, {0, 253, 0, 253}, {0, 261, 0, 261},
        {260, 260, 260, 260}, {0, 260, 260, 260}, {260, 0, 260, 260},
        {250, 260, 250, 260}, {260, 253, 260, 253}, {70, 0, 70, 0}, {0, 0xffffffffu, 0, 0xffffffffu},
    };
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
        pso_key raw = {.dfmt = cases[i][0], .sfmt = cases[i][1]}, k = raw;
        pso_key_norm(&k, 0);
        CHECK(k.dfmt == cases[i][2] && k.sfmt == cases[i][3], "live key resolves only a missing combined plane");
        pso_skey sk, parsed; char hex[sizeof sk * 2 + 1];
        pso_skey_from(&raw, nil, nil, 0, NULL, &sk); pso_skey_hex(&sk, hex);
        int rc = pso_skey_parse(hex, &parsed);
        CHECK(!rc, "historical prewarm row parses"); if (rc) continue;
        CHECK(parsed.k.dfmt == cases[i][2] && parsed.k.sfmt == cases[i][3], "prewarm and live formats agree");
        CHECK(pso_ds_valid(k.dfmt, k.sfmt) == (i < 8), "conflicting and non-renderable formats remain invalid");
        pso_key again = k; pso_key_norm(&again, 0);
        CHECK(again.dfmt == k.dfmt && again.sfmt == k.sfmt, "format normalization is idempotent");
    }
    CHECK(PSO_D16 == MTLPixelFormatDepth16Unorm && PSO_D32 == MTLPixelFormatDepth32Float && PSO_S8 == MTLPixelFormatStencil8
          && PSO_D32S8 == MTLPixelFormatDepth32Float_Stencil8 && PSO_X32S8 == MTLPixelFormatX32_Stencil8, "serialized constants match the Metal SDK");
}

static tex_t texture(int format) {
    static uint64_t serial = 980000;
    serial++;
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = serial, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = format, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
    return t;
}
static void seed(const tex_t *t) {
    id<MTLTexture> base = tex_mtl(t);
    CHECK(base != nil, "NVN target allocates"); if (!base) exit(1);
    id<MTLCommandBuffer> cb = q_cb();   // finish the production zero-fill before poisoning the planes
    MTLRenderPassDescriptor *p = [MTLRenderPassDescriptor new];
    if (t->d.format != NVN_FORMAT_STENCIL8) {
        p.depthAttachment.texture = base; p.depthAttachment.loadAction = MTLLoadActionClear;
        p.depthAttachment.storeAction = MTLStoreActionStore; p.depthAttachment.clearDepth = .75;
    }
    if (t->d.format == NVN_FORMAT_STENCIL8 || t->d.format == NVN_FORMAT_DEPTH24_STENCIL8 || t->d.format == NVN_FORMAT_DEPTH32F_STENCIL8) {
        p.stencilAttachment.texture = base; p.stencilAttachment.loadAction = MTLLoadActionClear;
        p.stencilAttachment.storeAction = MTLStoreActionStore; p.stencilAttachment.clearStencil = 0xa5;
    }
    [[cb renderCommandEncoderWithDescriptor:p] endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "initial plane values reach the GPU");
}
static NSData *read_plane(const tex_t *t, unsigned bpp, MTLBlitOption option) {
    id<MTLTexture> source = tex_mtl(t);
    CHECK(source != nil, "attachment exists for readback"); if (!source) exit(1);
    id<MTLBuffer> b = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
    CHECK(b != nil, "readback buffer allocates"); if (!b) exit(1);
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:source sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1)
        toBuffer:b destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:2048 options:option];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "literal plane readback completes");
    NSMutableData *result = [NSMutableData dataWithLength:64 * bpp];
    for (unsigned y = 0; y < 8; y++) memcpy((uint8_t *)result.mutableBytes + y * 8 * bpp, (uint8_t *)b.contents + y * 256, 8 * bpp);
    return result;
}
static NvProg *program(id<MTLLibrary> lib) {
    NvProg *p = [NvProg new];
    p->sh[0] = [NvShader new]; p->sh[1] = [NvShader new];
    strcpy(p->sh[0]->key, "ds-vs"); strcpy(p->sh[1]->key, "ds-fs"); p->sh[1]->stage = 1;
    p->sh[0]->fn = fn4_note([lib newFunctionWithName:@"v"], lib, @"v", nil);
    p->sh[1]->fn = fn4_note([lib newFunctionWithName:@"f"], lib, @"f", nil);
    p->sh[1]->rf.color_known = 1; p->sh[1]->rf.color_mask = 1;
    return p;
}

static void draws(NvProg *p) {
    uint32_t cache_before = g_pso.n;
    const struct { int format, dw, sw, color; uint32_t df, sf; } cases[] = {
        {0, 0, 0, 1, 0, 0},
        {NVN_FORMAT_DEPTH16, 1, 0, 1, 250, 0}, {NVN_FORMAT_DEPTH32F, 1, 0, 1, 252, 0},
        {NVN_FORMAT_STENCIL8, 0, 1, 1, 0, 253},
        {NVN_FORMAT_DEPTH24_STENCIL8, 1, 1, 1, 260, 260}, {NVN_FORMAT_DEPTH32F_STENCIL8, 1, 1, 1, 260, 260},
        {NVN_FORMAT_DEPTH32F, 1, 0, 1, 252, 0}, {0, 0, 0, 1, 0, 0}, {0, 0, 0, 0, 0, 0},
    };
    id<MTLRenderPipelineState> seen[sizeof cases / sizeof *cases]; memset(seen, 0, sizeof seen);
    tex_t color = texture(NVN_FORMAT_RGBA8);
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
        tex_t ds = texture(cases[i].format); if (cases[i].format) seed(&ds);
        state_reset(); memset(&R, 0, sizeof R);
        S.ds = (ds_st){.dt = cases[i].dw, .dw = cases[i].dw, .df = NVN_DEPTH_FUNC_ALWAYS, .st = cases[i].sw,
            .sf_f = NVN_STENCIL_FUNC_ALWAYS, .sf_b = NVN_STENCIL_FUNC_ALWAYS,
            .fail_f = NVN_STENCIL_OP_KEEP, .zfail_f = NVN_STENCIL_OP_KEEP, .zpass_f = NVN_STENCIL_OP_REPLACE,
            .fail_b = NVN_STENCIL_OP_KEEP, .zfail_b = NVN_STENCIL_OP_KEEP, .zpass_b = NVN_STENCIL_OP_REPLACE};
        S.st_vmask[0] = S.st_vmask[1] = S.st_wmask[0] = S.st_wmask[1] = 255;
        R.has_rt = R.has_sc = 1; R.sc = (p_scissor){0,0,8,8}; R.rt.n = cases[i].color;
        if (cases[i].color) { R.rt.color[0] = &color; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0,0,1,1); }
        if (cases[i].format) R.rt.depth = &ds;
        mtl_sub_begin(); id<MTL4RenderCommandEncoder> e = rp_begin_ex(0);
        CHECK(e != nil, "production pass opens");
        CHECK(g_pass.dfmt == cases[i].df && g_pass.sfmt == cases[i].sf, "physical formats match literal expected pipeline formats");
        uint64_t before = g_pb_legacy + g_pb_spec;
        id<MTLRenderPipelineState> ps = pso_get(p, nil); seen[i] = ps;
        CHECK(ps != nil, "production pipeline lookup succeeds");
        for (unsigned j = 0; j < i; j++) if (cases[i].color == cases[j].color && cases[i].df == cases[j].df && cases[i].sf == cases[j].sf) {
            CHECK(ps == seen[j], "returning to an effective format pair reuses its pipeline");
            CHECK(g_pb_legacy + g_pb_spec == before, "format transition cache hit compiles nothing");
        }
        // NOLINTBEGIN(clang-analyzer-osx.cocoa.RetainCount): dss_get retains the state in g_dss through hm_put_id's CFBridgingRetain
        if (e && ps) {
            id<MTLDepthStencilState> ds_state = dss_get(g_pass.hd, g_pass.hs);
            enc_r_pso(e, ps);
            enc_r_dss(e, ds_state);
            enc_r_stencil_ref(e, 0x5a, 0x5a);
            enc_r_viewport(e, (MTLViewport){0,0,8,8,0,1}); enc_r_scissor(e, (MTLScissorRect){0,0,8,8});
            enc_r_cull(e, MTLCullModeNone); enc_r_draw(e, MTLPrimitiveTypeTriangle, 0, 3);
        }
        // NOLINTEND(clang-analyzer-osx.cocoa.RetainCount)
        mtl_sub_commit(); mtl_drain(); CHECK(!mtl_last_commit_error(), "production draw completes without Metal errors");
        if (cases[i].color) {
            NSData *bytes = read_plane(&color, 4, MTLBlitOptionNone); const uint8_t *v = bytes.bytes; int good = 1;
            for (unsigned n = 0; n < 64; n++) good &= v[4*n] == 255 && v[4*n+1] == 0 && v[4*n+2] == 0 && v[4*n+3] == 255;
            CHECK(good, "draw writes literal red pixels through the resolved pipeline");
        }
        int combined = cases[i].format == NVN_FORMAT_DEPTH24_STENCIL8 || cases[i].format == NVN_FORMAT_DEPTH32F_STENCIL8;
        if (cases[i].format && cases[i].format != NVN_FORMAT_STENCIL8) {
            unsigned bpp = cases[i].format == NVN_FORMAT_DEPTH16 ? 2 : 4;
            NSData *bytes = read_plane(&ds, bpp, combined ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone); int good = 1;
            for (unsigned n = 0; n < 64; n++) {
                if (bpp == 2) good &= abs((int)((const uint16_t *)bytes.bytes)[n] - (cases[i].dw ? 16384 : 49151)) <= 1;
                else good &= ((const float *)bytes.bytes)[n] == (cases[i].dw ? .25f : .75f);
            }
            CHECK(good, "depth writes are correct");
        }
        if (combined || cases[i].format == NVN_FORMAT_STENCIL8) {
            NSData *bytes = read_plane(&ds, 1, combined ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionNone); int good = 1;
            for (unsigned n = 0; n < 64; n++) good &= ((const uint8_t *)bytes.bytes)[n] == (cases[i].sw ? 0x5a : 0xa5);
            CHECK(good, "stencil writes are correct");
        }
        if (cases[i].format) mtl_tex_release(&ds);
    }
    CHECK(g_pso.n == cache_before + 6, "five format pairs and the colour-free pass have distinct cache entries");
    mtl_tex_release(&color);
}

static void invalid_descriptors(NvProg *p) {
    const uint32_t cases[][2] = {{0,260}, {260,0}, {250,260}, {260,253}, {70,0}, {0,70}, {0xffffffffu,0}};
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) for (int compile = 0; compile <= 1; compile++) {
        pso_key k = {.dfmt = cases[i][0], .sfmt = cases[i][1], .samples = 1}; k.cfmt[0] = 70;
        NSError *error = nil;
        CHECK(!pso_build_ex(pso_desc(&k, p->sh[0], p->sh[1], nil, 0), 0, &error, compile), "invalid descriptor is rejected before either Metal compiler path");
        CHECK(error.code == 1 && [error.domain isEqual:@"nxnative.NVN.Pipeline"], "invalid descriptor reports an explicit input error");
    }
    // Non-color-renderable colour attachments (e.g. Depth32Float from #3462) must be rejected before either Metal compiler path can abort or silently specialize.
    const uint32_t bad_color[] = {PSO_D32, PSO_D16, PSO_S8, PSO_D32S8, PSO_X32S8, 130, 1, 0xffffffffu};
    const int slots[] = {0, 3};
    for (unsigned s = 0; s < sizeof slots / sizeof *slots; s++)
        for (unsigned i = 0; i < sizeof bad_color / sizeof *bad_color; i++)
            for (int compile = 0; compile <= 1; compile++) {
                pso_key k = {.samples = 1}; k.cfmt[slots[s]] = bad_color[i];
                NSError *error = nil;
                CHECK(!pso_build_ex(pso_desc(&k, p->sh[0], p->sh[1], nil, 0), 0, &error, compile), "non-color-renderable attachment is rejected before either Metal compiler path");
                CHECK(error.code == 1 && [error.domain isEqual:@"nxnative.NVN.Pipeline"], "non-color-renderable attachment reports an explicit input error");
            }
}

// #3462: a depth texture on a colour slot is shadowed only through a matching colour view; without one it is omitted from the pass and prediction instead of producing cfmt=Depth32Float.
// Prewarm parsing also drops any historical row whose colour or depth/stencil formats are not renderable.
static void depth_as_color_and_prewarm(NvProg *p) {
    tex_t d32 = texture(NVN_FORMAT_DEPTH32F), color = texture(NVN_FORMAT_RGBA8);
    id<MTLTexture> mt_d32 = tex_mtl(&d32);
    CHECK(mt_d32 != nil && mt_d32.pixelFormat == MTLPixelFormatDepth32Float, "Depth32Float test texture allocates");
    if (!mt_d32) return;
    // Prediction agrees with attach(): unshadowed depth on a colour slot resolves to Invalid (0); R32F colour view resolves to R32Float (55).
    view_t r32v = {.set_format = 1, .format = NVN_FORMAT_R32F};
    view_t d32v = {.set_format = 1, .format = NVN_FORMAT_DEPTH32F};
    CHECK(rt_view_fmt_predict(&d32, mt_d32, NULL, 0) == MTLPixelFormatInvalid, "prediction omits unshadowed depth texture on a colour slot");
    CHECK(rt_view_fmt_predict(&d32, mt_d32, &d32v, 1) == MTLPixelFormatInvalid, "prediction omits depth-viewed depth texture on a colour slot");
    CHECK(rt_view_fmt_predict(&d32, mt_d32, &r32v, 1) == MTLPixelFormatR32Float, "prediction keeps R32Float shadow format for colour-viewed Depth32Float");

    // Live pass with Depth32Float in color slot 0 (no colour view) beside a valid colour slot 1: slot 0 is dropped, g_pass.cfmt[0] stays 0.
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = R.has_sc = 1; R.sc = (p_scissor){0, 0, 8, 8}; R.rt.n = 2;
    R.rt.color[0] = &d32; R.rt.color[1] = &color;
    mtl_sub_begin(); id<MTL4RenderCommandEncoder> e = rp_begin_ex(0);
    CHECK(e != nil, "pass opens with valid sibling colour target when unshadowed depth colour slot is omitted");
    CHECK(g_pass.cfmt[0] == 0 && g_pass.cfmt[1] == MTLPixelFormatRGBA8Unorm, "unshadowed Depth32Float never enters g_pass.cfmt");
    mtl_sub_commit(); mtl_drain(); CHECK(!mtl_last_commit_error(), "omitted depth-as-colour pass completes cleanly");

    // Live pass with Depth32Float in color slot 0 through an R32F view: shadowed to R32Float (55).
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = R.has_sc = 1; R.sc = (p_scissor){0, 0, 8, 8}; R.rt.n = 1;
    R.rt.color[0] = &d32; R.rt.has_cview[0] = 1; R.rt.cview[0] = r32v;
    mtl_sub_begin(); e = rp_begin_ex(0);
    CHECK(e != nil, "colour-viewed Depth32Float opens through shadow");
    CHECK(g_pass.cfmt[0] == MTLPixelFormatR32Float, "colour-viewed Depth32Float records R32Float in g_pass.cfmt");
    mtl_sub_commit(); mtl_drain(); CHECK(!mtl_last_commit_error(), "shadowed Depth32Float pass completes cleanly");

    // warm_parse skips R rows with non-color-renderable cfmt (such as historical Depth32Float) while retaining valid rows.
    char tmp[] = "/tmp/t_pso_ds_warm.XXXXXX"; int fd = mkstemp(tmp);
    CHECK(fd >= 0, "temporary prewarm list creates");
    if (fd >= 0) {
        pso_key bad = {.samples = 1}, good = {.samples = 1}; bad.cfmt[0] = PSO_D32; good.cfmt[0] = MTLPixelFormatR32Float;
        pso_key fz_int = {.samples = 1, .fsfn = (void *)1}, fz_flt = {.samples = 1, .fsfn = (void *)1}, plain_int = {.samples = 1};
        fz_int.cfmt[0] = fz_flt.cfmt[0] = plain_int.cfmt[0] = MTLPixelFormatR8Unorm;
        fz_int.cfmt[1] = fz_flt.cfmt[1] = plain_int.cfmt[1] = MTLPixelFormatR32Uint;
        pso_fz_desc d_int = {.kind = 1, .fbmask = 0x3}, d_flt = {.kind = 1, .fbmask = 0x1};
        pso_skey sbad, sgood, sfz_int, sfz_flt, splain_int;
        char hbad[sizeof sbad * 2 + 1], hgood[sizeof sgood * 2 + 1], hfz_int[sizeof sfz_int * 2 + 1], hfz_flt[sizeof sfz_flt * 2 + 1], hplain_int[sizeof splain_int * 2 + 1];
        pso_skey_from(&bad, p->sh[0], p->sh[1], 0, NULL, &sbad); pso_skey_hex(&sbad, hbad);
        pso_skey_from(&good, p->sh[0], p->sh[1], 0, NULL, &sgood); pso_skey_hex(&sgood, hgood);
        pso_skey_from(&fz_int, p->sh[0], p->sh[1], 1, &d_int, &sfz_int); pso_skey_hex(&sfz_int, hfz_int);
        pso_skey_from(&fz_flt, p->sh[0], p->sh[1], 1, &d_flt, &sfz_flt); pso_skey_hex(&sfz_flt, hfz_flt);
        pso_skey_from(&plain_int, p->sh[0], p->sh[1], 0, NULL, &splain_int); pso_skey_hex(&splain_int, hplain_int);
        dprintf(fd, "R\t%s\nR\t%s\nR\t%s\nR\t%s\nR\t%s\n", hbad, hgood, hfz_int, hfz_flt, hplain_int); close(fd);
        NSMutableDictionary<NSString *, NSString *> *saved_map = g_shmap;
        g_shmap = [@{@"ds-vs": @"vertex", @"ds-fs": @"pixel"} mutableCopy];
        long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(@[@(tmp)], &lines);
        g_shmap = saved_map;
        unlink(tmp);
        CHECK(lines == 3 && tasks.count == 1 && tasks[0]->rs.count == 3, "warm_parse drops Depth32Float and integer tile-read rows while keeping valid rows");
        if (tasks.count == 1 && tasks[0]->rs.count == 3) {
            pso_skey got0, got1, got2;
            [tasks[0]->rs[0] getBytes:&got0 length:sizeof got0];
            [tasks[0]->rs[1] getBytes:&got1 length:sizeof got1];
            [tasks[0]->rs[2] getBytes:&got2 length:sizeof got2];
            CHECK(got0.k.cfmt[0] == MTLPixelFormatR32Float && got1.fz && got1.fz_desc.fbmask == 0x1 && !got2.fz && got2.k.cfmt[1] == MTLPixelFormatR32Uint,
                  "retained warm_parse rows keep float tile-read and non-tile integer rows only");
        }
    }
    mtl_tex_release(&d32); mtl_tex_release(&color);
}

static void prediction(id<MTLLibrary> lib) {
    NvProg *p = program(lib); static prog_t pg = {.serial = 980100}; serial_put(pg.serial, p);
    state_reset(); S.prog = &pg; memset(&g_pass, 0, sizeof g_pass); g_pass.cfmt[0] = 70; g_pass.dfmt = g_pass.sfmt = 260; g_pass.samples = 1;
    uint8_t commands[1024] = {0}; p_draw draw = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3};
    unsigned size = (unsigned)((8 + sizeof draw + 7) & ~7u); op_hdr h = {OP_DRAW, size}, end = {OP_END, 8};
    memcpy(commands, &h, 8); memcpy(commands + 8, &draw, sizeof draw); memcpy(commands + size, &end, 8);
    g_exec_next = commands; uint64_t before = g_pp_kicked;
    pso_predict_rest_(); g_exec_next = NULL;
    CHECK(g_pp_kicked - before == 2, "prediction compiles only the paired and attachment-free variants");
    pso_key pending[PSO_PEND_MAX]; int n = 0;
    pthread_mutex_lock(&g_pp_mu);
    for (int i = 0; i < PSO_PEND_MAX; i++) if (g_pp[i].used) pending[n++] = g_pp[i].k;
    pthread_mutex_unlock(&g_pp_mu);
    CHECK(n == 2, "single-plane alternatives deduplicate before background compilation");
    for (int i = 0; i < n; i++) {
        CHECK((!pending[i].dfmt && !pending[i].sfmt) || (pending[i].dfmt == 260 && pending[i].sfmt == 260), "every speculative key has a legal effective format pair");
        CHECK(pso_pend_take(&pending[i]) != nil, "predicted pipeline compiles and can be claimed");
    }
}

// The draw's pipeline is cached and its base made: the attachment-free variant shares that base, so the prediction hands nothing to the background for it, asks no archive,
// and leaves it out of its next candidates. Without Metal 4 bases it is built as before
static void prediction_made_base(id<MTLLibrary> lib) {
    NvProg *p = program(lib); static prog_t pg = {.serial = 980101}; serial_put(pg.serial, p);
    state_reset(); S.prog = &pg; memset(&g_pass, 0, sizeof g_pass); g_pass.cfmt[0] = 70; g_pass.dfmt = g_pass.sfmt = 260; g_pass.samples = 1;
    pso_key k, alt; pso_key_fill(&k, p->sh[0], p->sh[1], g_pass.cfmt, 260, 260, 1, 0); pso_key_fill(&alt, p->sh[0], p->sh[1], g_pass.cfmt, 0, 0, 1, 0);
    NSError *error = nil; id<MTLRenderPipelineState> ps = pso_build(pso_desc(&k, p->sh[0], p->sh[1], nil, 0), !k.border, &error);
    CHECK(ps != nil, "the drawn pipeline builds"); if (!ps) return;
    hm_put_id(&g_pso, &k, ps);
    CHECK(pso_base_made(&alt, p->sh[0], p->sh[1]) == (g_comp4 != nil), "the attachment-free variant's base is the drawn pipeline's");
    uint8_t commands[1024] = {0}; p_draw draw = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3};
    unsigned size = (unsigned)((8 + sizeof draw + 7) & ~7u); op_hdr h = {OP_DRAW, size}, end = {OP_END, 8};
    memcpy(commands, &h, 8); memcpy(commands + 8, &draw, sizeof draw); memcpy(commands + size, &end, 8);
    for (int round = 0; round < 2; round++) {
        uint64_t kicked = g_pp_kicked, asks = g_arch_asks, specs = g_pb_spec; uint32_t easy = g_pp_easy.n;
        state_reset(); S.prog = &pg; g_exec_next = commands; pso_predict_rest_(); g_exec_next = NULL;
        if (!g_comp4) {
            CHECK(g_pp_kicked - kicked == 1, "with no bases the attachment-free variant is handed to the background");
            CHECK(pso_pend_take(&alt) != nil, "and can be claimed");
            continue;
        }
        CHECK(g_pp_kicked == kicked, "a predicted key whose base is made is not handed to the background");
        CHECK(g_arch_asks == asks && g_pb_spec == specs, "and the prediction makes no pipeline for it");
        CHECK(hm_get_id(&g_pp_easy, &alt) != nil && g_pp_easy.n == easy + !round, "it is remembered once, and left out of the next prediction's candidates");
    }
    uint64_t built = g_pb_built;
    if (g_comp4) CHECK(pso_build_ex(pso_desc(&alt, p->sh[0], p->sh[1], nil, 0), !alt.border, &error, 0) != nil && g_pb_built == built, "its draw takes the pipeline without compiling");
}

// A key that already drew with a stand-in asked for its own build then (pso_pend_demand): the prediction leaves it out of its candidates instead of asking whether its base
// is made (a descriptor on the submit thread) in every submission until that build lands (issue #2438). Its attachment-free variant, with no stand-in, is still handed over
static void prediction_standin(id<MTLLibrary> lib, id<MTLLibrary> other) {
    NvProg *p = program(lib); static prog_t pg = {.serial = 980102}; serial_put(pg.serial, p);
    state_reset(); S.prog = &pg; memset(&g_pass, 0, sizeof g_pass); g_pass.cfmt[0] = 70; g_pass.dfmt = g_pass.sfmt = 260; g_pass.samples = 1;
    pso_key k, alt; pso_key_fill(&k, p->sh[0], p->sh[1], g_pass.cfmt, 260, 260, 1, 0); pso_key_fill(&alt, p->sh[0], p->sh[1], g_pass.cfmt, 0, 0, 1, 0);
    NvProg *q = program(other); pso_key ko; pso_key_fill(&ko, q->sh[0], q->sh[1], g_pass.cfmt, 260, 260, 1, 0);
    NSError *error = nil; id<MTLRenderPipelineState> stand = pso_build(pso_desc(&ko, q->sh[0], q->sh[1], nil, 0), !ko.border, &error);   // any pipeline: only its presence counts
    CHECK(stand != nil, "a stand-in pipeline builds"); if (!stand) return;
    hm_put_id(&g_pso_hy, &k, stand);
    uint8_t commands[1024] = {0}; p_draw draw = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3};
    unsigned size = (unsigned)((8 + sizeof draw + 7) & ~7u); op_hdr h = {OP_DRAW, size}, end = {OP_END, 8};
    memcpy(commands, &h, 8); memcpy(commands + 8, &draw, sizeof draw); memcpy(commands + size, &end, 8);
    uint64_t kicked = g_pp_kicked, admitted = g_pp_admit;
    g_exec_next = commands; pso_predict_rest_(); g_exec_next = NULL;
    CHECK(g_pp_kicked - kicked == 1 && g_pp_admit - admitted == 1, "the key with a stand-in is no candidate; its attachment-free variant is handed over");
    pthread_mutex_lock(&g_pp_mu); int has_k = pso_pend_find(&k) >= 0, has_alt = pso_pend_find(&alt) >= 0; pthread_mutex_unlock(&g_pp_mu);
    CHECK(!has_k && has_alt, "the build handed over is the attachment-free variant's");
    CHECK(pso_pend_take(&alt) != nil, "and can be claimed");
}

// #3506: a fragment shader writing [[depth(any)]] drawn into a pass without a depth attachment. Metal 4 names no depth format and keeps main0; classic MTLDevice rejects
// depthAttachmentPixelFormat=Invalid when the fragment writes depth, so pso_desc specializes main0_u with DMSH_TYPED_DEPTH_FC=false. Both paths draw colour cleanly in a
// depthless pass and preserve depth writes when a depth attachment is present (including a depth-only fragment shader).
static void depth_writer_without_depth_attachment(void) {
    NSError *error = nil;
    NSString *src = [NSString stringWithFormat:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "constant bool dm_ui0 [[function_constant(%d)]];\n"
        "constant bool dm_si0 [[function_constant(%d)]];\n"
        "constant bool dm_uf0 = !dm_ui0 && !dm_si0;\n"
        "constant bool dm_wd [[function_constant(%d)]];\n"
        "vertex float4 v(uint n[[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[n],.25,1); }\n"
        "struct OutCD { float4 m_0 [[color(0)]]; float gl_FragDepth [[depth(any)]]; };\n"
        "static OutCD body_cd() { return { float4(0, 1, 0, 1), 0.375f }; }\n"
        "fragment OutCD f_cd() { return body_cd(); }\n"
        "struct OutCD_u { float4 m_0 [[color(0), function_constant(dm_uf0)]]; uint4 m_0_ui [[color(0), function_constant(dm_ui0)]]; int4 m_0_si [[color(0), function_constant(dm_si0)]]; float gl_FragDepth [[depth(any), function_constant(dm_wd)]]; };\n"
        "fragment OutCD_u f_cd_u() { OutCD out = body_cd(); OutCD_u r = {}; if (dm_ui0) r.m_0_ui = as_type<uint4>(out.m_0); else if (dm_si0) r.m_0_si = as_type<int4>(out.m_0); else r.m_0 = out.m_0; if (dm_wd) r.gl_FragDepth = out.gl_FragDepth; return r; }\n"
        "struct OutDO { float gl_FragDepth [[depth(any)]]; };\n"
        "fragment OutDO f_do() { return { 0.375f }; }\n"
        "struct OutDO_u { float gl_FragDepth [[depth(any), function_constant(dm_wd)]]; };\n"
        "fragment OutDO_u f_do_u() { OutDO_u r = {}; if (dm_wd) r.gl_FragDepth = 0.375f; return r; }\n",
        DMSH_UINT_FC, DMSH_SINT_FC, DMSH_TYPED_DEPTH_FC];
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&error];
    CHECK(lib != nil, "depth-writer synthetic library compiles"); if (!lib) return;

    NvProg *p = [NvProg new]; p->sh[0] = [NvShader new]; p->sh[1] = [NvShader new];
    strcpy(p->sh[0]->key, "dw-vs"); strcpy(p->sh[1]->key, "dw-fs"); p->sh[1]->stage = 1;
    p->sh[0]->fn = fn4_note([lib newFunctionWithName:@"v"], lib, @"v", nil);
    p->sh[1]->fn = fn4_note([lib newFunctionWithName:@"f_cd"], lib, @"f_cd", nil);
    p->sh[1]->u_name = @"f_cd_u"; p->sh[1]->u_depth = 1; p->sh[1]->ulib = lib; p->sh[1]->ulib_state = 1;
    p->sh[1]->rf.color_known = 1; p->sh[1]->rf.color_mask = 1; p->sh[1]->rf.fcols_known = 1; p->sh[1]->rf.fcols = 1;

    // 1. Colour + depth shader into a pass with NO depth attachment: succeeds on both MTLDevice and Metal 4, draws green.
    tex_t color = texture(NVN_FORMAT_RGBA8);
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = R.has_sc = 1; R.sc = (p_scissor){0,0,8,8}; R.rt.n = 1; R.rt.color[0] = &color; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1,0,0,1);
    mtl_sub_begin(); id<MTL4RenderCommandEncoder> e = rp_begin_ex(0);
    CHECK(e != nil && g_pass.dfmt == 0, "depthless pass opens for depth-writing fragment shader");
    pso_key dk; pso_key_fill(&dk, p->sh[0], p->sh[1], g_pass.cfmt, 0, 0, 1, 0);
    MTLRenderPipelineDescriptor *dd = pso_desc(&dk, p->sh[0], p->sh[1], nil, 0);
    CHECK(g_comp4 ? (dd.fragmentFunction == p->sh[1]->fn) : (dd.fragmentFunction != p->sh[1]->fn),
          "MTLDevice strips depth through main0_u while Metal 4 keeps main0");
    id<MTLRenderPipelineState> ps = pso_get(p, nil);
    CHECK(ps != nil, "depth-writing fragment shader builds pipeline without a depth attachment");
    if (e && ps) {
        enc_r_pso(e, ps); enc_r_dss(e, dss_get(0, 0));
        enc_r_viewport(e, (MTLViewport){0,0,8,8,0,1}); enc_r_scissor(e, (MTLScissorRect){0,0,8,8});
        enc_r_cull(e, MTLCullModeNone); enc_r_draw(e, MTLPrimitiveTypeTriangle, 0, 3);
    }
    mtl_sub_commit(); mtl_drain(); CHECK(!mtl_last_commit_error(), "depthless draw completes without Metal errors");
    NSData *rgba = read_plane(&color, 4, MTLBlitOptionNone);
    const uint32_t *px = rgba.bytes; int green = 1;
    for (int i = 0; i < 64; i++) if (px[i] != 0xff00ff00u) green = 0;
    CHECK(green, "depthless draw of depth-writing fragment shader renders colour attachment");

    // 2. Same shader into a pass WITH a depth attachment: writes both colour and custom depth 0.375.
    tex_t ds = texture(NVN_FORMAT_DEPTH32F); seed(&ds);
    state_reset(); memset(&R, 0, sizeof R);
    S.ds = (ds_st){.dt = 1, .dw = 1, .df = NVN_DEPTH_FUNC_ALWAYS};
    R.has_rt = R.has_sc = 1; R.sc = (p_scissor){0,0,8,8}; R.rt.n = 1; R.rt.color[0] = &color; R.rt.depth = &ds;
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1,0,0,1);
    mtl_sub_begin(); e = rp_begin_ex(0);
    ps = pso_get(p, nil);
    CHECK(ps != nil, "depth-writing fragment shader builds pipeline with a depth attachment");
    if (e && ps) {
        enc_r_pso(e, ps); enc_r_dss(e, dss_get(1, 0));
        enc_r_viewport(e, (MTLViewport){0,0,8,8,0,1}); enc_r_scissor(e, (MTLScissorRect){0,0,8,8});
        enc_r_cull(e, MTLCullModeNone); enc_r_draw(e, MTLPrimitiveTypeTriangle, 0, 3);
    }
    mtl_sub_commit(); mtl_drain(); CHECK(!mtl_last_commit_error(), "depth draw completes without Metal errors");
    NSData *zdata = read_plane(&ds, 4, MTLBlitOptionNone);
    const float *zf = zdata.bytes; int zok = 1;
    for (int i = 0; i < 64; i++) if (fabsf(zf[i] - 0.375f) > 1e-5f) zok = 0;
    CHECK(zok, "depth-writing fragment shader writes custom gl_FragDepth when depth attachment is present");

    // 3. Depth-only fragment shader into a pass with NO depth attachment: builds cleanly on both paths.
    NvProg *pdo = [NvProg new]; pdo->sh[0] = p->sh[0]; pdo->sh[1] = [NvShader new];
    strcpy(pdo->sh[1]->key, "do-fs"); pdo->sh[1]->stage = 1;
    pdo->sh[1]->fn = fn4_note([lib newFunctionWithName:@"f_do"], lib, @"f_do", nil);
    pdo->sh[1]->u_name = @"f_do_u"; pdo->sh[1]->u_depth = 1; pdo->sh[1]->ulib = lib; pdo->sh[1]->ulib_state = 1;
    pdo->sh[1]->rf.color_known = 1; pdo->sh[1]->rf.color_mask = 0;
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = R.has_sc = 1; R.sc = (p_scissor){0,0,8,8}; R.rt.n = 1; R.rt.color[0] = &color;
    mtl_sub_begin(); e = rp_begin_ex(0);
    ps = pso_get(pdo, nil);
    CHECK(ps != nil, "depth-only fragment shader builds pipeline without a depth attachment");
    mtl_sub_commit(); mtl_drain();
    mtl_tex_release(&ds); mtl_tex_release(&color);
}

int main(int argc, char **argv) { @autoreleasepool {
    keys();
    if (argc == 2 && !strcmp(argv[1], "--keys-only")) { printf("depth/stencil keys: %d checks, %d failed\n", checks, failed); return failed != 0; }
    setenv("DM_PSO_ARCHIVE", "off", 1); setenv("DM_PSO_MANIFEST", "off", 1); setenv("DM_PSO_USER", "/dev/null", 1);
    setenv("DM_PSO_PREBUILD", "0", 1); setenv("DM_PSO_HYBRID", "0", 1); setenv("DM_NVN_PREDICT", "0", 1);
    mtl_init(); NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint n[[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[n],.25,1); }\n"
        "fragment float4 f() { return float4(1,0,0,1); }\n" options:nil error:&error];
    CHECK(lib != nil, "synthetic shaders compile"); if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 1; }
    id<MTLLibrary> fresh = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint n[[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[n],.5,1); }\n"
        "fragment float4 f() { return float4(0,1,0,1); }\n" options:nil error:&error];   // no base made from it: its predicted keys need a compile
    CHECK(fresh != nil, "second synthetic library compiles"); if (!fresh) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 1; }
    id<MTLLibrary> cold = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint n[[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[n],.75,1); }\n"
        "fragment float4 f() { return float4(0,0,1,1); }\n" options:nil error:&error];   // no base made from it either, for the stand-in case
    CHECK(cold != nil, "third synthetic library compiles"); if (!cold) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 1; }
    NvProg *p = program(lib); draws(p); invalid_descriptors(p); depth_as_color_and_prewarm(p); prediction(fresh); prediction_made_base(lib); prediction_standin(cold, lib); depth_writer_without_depth_attachment();
    const char *mode = getenv("DM_PSO_MTL4");
    CHECK((g_comp4 != nil) == (!mode || strcmp(mode, "0") != 0), "requested pipeline compiler path is exercised");
    printf("depth/stencil pipelines: %d checks, %d failed (%s)\n", checks, failed, g_comp4 ? "Metal 4" : "MTLDevice");
    return failed != 0;
} }
