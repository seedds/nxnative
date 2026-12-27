// nn::ndve's movie networks run by the host's kernels (dm/gfx/msl/ndve_engine.metal) instead of their translated dispatches (on by default; DM_NDVE_ENGINE=0 runs the
// game's, ab alternates with DM_AB). Included by nvn_mtl.m; shaders.md, "The NDVE movie network by the host". Bound to the library's models, not to a game: nn::ndve (a
// Nintendo library linked into main, nn::ndve::RouleauArchiveIO) reads a Rouleau archive whose network is the U-Net below: its compute shaders (the keys here are their
// contents' hashes) and its weights. Any game that ships a model runs these keys with these weights; the archive holds no layer graph (the library's code does), so the graph
// is written here, and each model's weights' offsets follow from it. Three models (k_ndve_m), the same graph over a 1920x1080 picture packed 2x2 at 960x540 (16 / 32 / 64
// channels, HMMA.16816.F16 convolutions):
// - vid_seq5 (Ocarina of Time, Movie/Ndve/Ndve-Nvn2-vid_seq5.dat, 0x3c320 bytes of weights): 14 compute dispatches a frame, the colour conversion 49dff010 (NV12 -> RGBA8,
//   from the archive's NDSR pack), eleven of the U-Net, 5a7d69b0 (the last convolution, added to the picture, into an RGB10A2 image) and the resampler 4f41ccf2 (the model's
//   4/3, to 2560x1440). The host skips the eleven, computes the whole network at 5a7d69b0 from the picture the first of them read, with the weights and biases the game
//   bound, into the image 5a7d69b0 writes, and runs its own resampler at 4f41ccf2. 49dff010 stays the game's.
// - rouleau_resource-legacy (Tears of the Kingdom - Nintendo Switch 2 Edition, Lib/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.sarc.zs, 0x3bb20 bytes of weights): the
//   same U-Net, other weights and shaders, 12 network dispatches a frame over a picture the game converts to RGBA16F (c3e513ca, its own); the last (f7811189) adds its
//   convolution to the picture into an RGBA16F image, which the game's own 2x resampler (c34b4c9f) and dither (56bb8fc9) then take to 3840x2160. The host skips the eleven,
//   computes the whole network at f7811189 into the image it writes; the three other dispatches stay the game's.
// - RouleauForCinematics-vid_seq_2 (Metroid Prime 4: Beyond - Nintendo Switch 2 Edition, RouleauForCinematics-Nvn2[-Legacy]-vid_seq_2.dat, 0x3c320 bytes of weights in
//   vid_seq5's layout): vid_seq5's eleven layers in its order, other shaders, over an RGBA8 picture into an RGBA16F image; no resampler. The host computes the network at
//   the last layer (5913d8ee) as for rouleau_resource-legacy; the game's NDSR shaders stay its own.
// The kernels do the translated shaders' arithmetic in their order (each HMMA as dmsh_rewrite.py's HMMA_BODY does it), so the output bits are theirs
// (dm/gfx/tests/test_ndve_engine.py). Recognition: the model's keys in order, the weights and biases each dispatch binds at the offsets the graph gives, the picture and
// image sizes and formats, the resampler's constants. Anything else (another model, other bindings or sizes, a dispatch out of order, no library) leaves the game's
// dispatches running, logged once; a deviation after some dispatches were skipped turns the host's network off for the rest of the run, and that frame's movie picture is
// not updated. The intermediate tensors the skipped dispatches would have written stay unwritten: the network reads them only within the frame's sequence

enum { NDVE_N = 14, NDVE_RN = 12, NDVE_L = 12, NDVE_NM = 3 };   // the most dispatches a model looks at, the network's dispatches with weights, the models
static const char k_ndve_keys[NDVE_N][17] = {"49dff010b9832251", "ba079f68ae288dba", "a8b4fb48fee0ccf8", "e2eebd7ba18fe35f", "e6be82d835fbe4d3", "9442573ee4ace011",
    "0a56002cdc7e1fce", "0a56002cdc7e1fce", "d15370a382630d4e", "e6be82d835fbe4d3", "7f7ff0f36b54d90f", "a8b4fb48fee0ccf8", "5a7d69b067a7f011", "4f41ccf24f163e0d"};
static const char k_rl_keys[NDVE_RN][17] = {"95ac1573b9fb3057", "c6c355bcbd668eca", "d0a866bd59c019d5", "79a15d277c2f6dfc", "39915262f34c8754", "869a78e5762955a9",
    "869a78e5762955a9", "016450f887ebdd25", "79a15d277c2f6dfc", "847d15735810a0e9", "c6c355bcbd668eca", "f781118901f49a85"};
static const char k_mp4_keys[NDVE_RN][17] = {"d72795860d69aac4", "73b0df53afa506db", "ee9289699d770cf7", "22f55b9701139687", "7399b2d81e56a443", "91431af7235d0d56",
    "91431af7235d0d56", "0974ba2f5be53c82", "22f55b9701139687", "e0acaa7a99c6066d", "73b0df53afa506db", "5913d8ee1926d54d"};
typedef struct {
    const char *name;
    int n;                          // the dispatches of a movie frame the engine looks at: their keys, in order
    const char (*keys)[17];
    int first;                      // the first layer's position among them (behind the colour conversion, or first)
    int colour;                     // the colour conversion's position: the game's own dispatch, where a new frame's sequence starts; -1 when it is not among them
    int resampler;                  // the resampler's position: the engine's own; -1 when the game's runs on
    uint32_t wbytes;                // the model's weights and biases, bytes
    int bias_first;                 // the archive's layout: 0, each layer's weights then its biases, each padded to 256 bytes but the last biases; 1, each layer's biases then its weights, no padding
    const uint8_t order[NDVE_L];    // bias_first: the layers in the archive's order, as positions among a frame's network dispatches
    MTLPixelFormat pic_fmt, out_fmt;   // the picture the network adds its output to, and the image the last layer writes
} ndve_model;
static const ndve_model k_ndve_m[NDVE_NM] = {
    {"vid_seq5", NDVE_N, k_ndve_keys, 1, 0, 13, 0x3c320, 0, {0}, MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGB10A2Unorm},
    {"rouleau_resource-legacy", NDVE_RN, k_rl_keys, 0, -1, -1, 0x3bb20, 1, {3, 4, 5, 6, 7, 8, 9, 10, 11, 0, 1, 2}, MTLPixelFormatRGBA16Float, MTLPixelFormatRGBA16Float},
    {"RouleauForCinematics-vid_seq_2", NDVE_RN, k_mp4_keys, 0, -1, -1, 0x3c320, 0, {0}, MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGBA16Float}};

// The host's network: its kernels (ndve_engine.metal), its tensors (f16 NHWC with a zero border), one layer table
typedef struct { uint32_t W, H, tiles_x, tiles_y; } ndve_args;
enum { NT_X0, NT_A, NT_S16, NT_B32, NT_S32, NT_E32, NT_C64, NT_D64, NT_N };
static const int k_ndve_t[NT_N][3] = {{960, 540, 16}, {960, 540, 16}, {960, 540, 16}, {480, 270, 32}, {480, 270, 32}, {480, 270, 32}, {240, 135, 64}, {240, 135, 64}};
enum { NK_PACK, NK_C16, NK_C32, NK_C64, NK_D16, NK_D32, NK_U64, NK_U32, NK_OUT, NK_LUMA, NK_RS, NK_CMP, NK_N };
static const char *k_ndve_kern[NK_N] = {"pack_input", "conv3s_16_16", "conv3s_32_32", "conv3s_64_64", "down_16_32", "down_32_64", "up_64_32", "up_32_16", "out_16", "rs_luma", "resample", "cmp_img"};
static const int k_ndve_ry[NK_N] = {0, 4, 2, 1, 2, 1, 1, 2, 4, 0, 0, 0};
// each kernel's weights: taps, input channels, output channels (w[tap][k][n] halves), then N biases
static const int k_ndve_shape[NK_N][3] = {{0, 0, 0}, {9, 16, 16}, {9, 32, 32}, {9, 64, 64}, {4, 16, 32}, {4, 32, 64}, {4, 64, 32}, {4, 32, 16}, {9, 16, 16}, {0, 0, 0}, {0, 0, 0}, {0, 0, 0}};
typedef struct { int k, in, out, skip, layer; } ndve_layer;   // layer: the network dispatch it stands for, 1 to 12 (the position its key has in vid_seq5's frame)
static const ndve_layer k_ndve_l[] = {
    {NK_PACK, -1, NT_X0, -1, 0}, {NK_C16, NT_X0, NT_A, -1, 1}, {NK_C16, NT_A, NT_S16, -1, 2}, {NK_D16, NT_S16, NT_B32, -1, 3}, {NK_C32, NT_B32, NT_S32, -1, 4},
    {NK_D32, NT_S32, NT_C64, -1, 5}, {NK_C64, NT_C64, NT_D64, -1, 6}, {NK_C64, NT_D64, NT_C64, -1, 7}, {NK_U64, NT_C64, NT_B32, NT_S32, 8}, {NK_C32, NT_B32, NT_E32, -1, 9},
    {NK_U32, NT_E32, NT_A, NT_S16, 10}, {NK_C16, NT_A, NT_X0, -1, 11}, {NK_OUT, NT_X0, -1, -1, 12}};
enum { NDVE_NL = sizeof k_ndve_l / sizeof k_ndve_l[0] };
// Winograd F(2x2, 3x3) kernels for the eight 3x3 U-Net layers (A4_hybrid, DM_NDVE_WINO=1 default; 0 = stock)
enum { NWK_XFORM, NWK_IN, NWK_W16, NWK_W32, NWK_W64, NWK_OUT, NWK_N };
static const char *k_ndve_wkern[NWK_N] = {"wino_xform", "win_2f", "w_s16_2f", "w_s32_2f", "w_s64_1f", "wout_2f"};
typedef struct { uint32_t K, N; } ndve_wino_xargs;
static uint32_t g_ndve_woff[NDVE_L], g_ndve_wbytes;
// Each network dispatch's weights and biases (storage buffer registers 2 / 3), bytes from the start of the model's table: by the model's layout (ndve_model) over the
// layers, as Ocarina of Time, Tears of the Kingdom and Metroid Prime 4 bind them (dm/gfx/tests/test_ndve_engine.py). [model][the layer - 1]
static uint32_t g_ndve_w[NDVE_NM][NDVE_L], g_ndve_b[NDVE_NM][NDVE_L];
static int ndve_offsets(int m) {
    const ndve_model *M = &k_ndve_m[m]; uint32_t o = 0;
    for (int j = 0; j < NDVE_L; j++) {
        const int p = M->bias_first ? M->order[j] + 1 : j + 1;
        int i = 0; while (k_ndve_l[i].layer != p) i++;
        const int *sh = k_ndve_shape[k_ndve_l[i].k]; const uint32_t wn = (uint32_t)(sh[0] * sh[1] * sh[2] * 2), bn = (uint32_t)sh[2] * 2;
        if (M->bias_first) { g_ndve_b[m][p - 1] = o; o += bn; g_ndve_w[m][p - 1] = o; o += wn; }
        else { g_ndve_w[m][p - 1] = o; o += (wn + 255) & ~255u; g_ndve_b[m][p - 1] = o; o += j == NDVE_L - 1 ? bn : (bn + 255) & ~255u; }
    }
    return o == M->wbytes;
}
static struct {
    _Atomic int state;   // 0 not started, 1 building (background), 2 ready, -1 failed
    id<MTLComputePipelineState> ps[NK_N], wps[NWK_N];
    id<MTLBuffer> t[NT_N], args, wargs, wino_w, luma;
    id<MTL4ArgumentTable> at;
    uint64_t wino_w0, wino_wgpu, wino_pgen, wino_sgen, wino_fence, wino_hash;
    int wino_valid, wino_model, wino_hash_valid;
    int pos;             // the network's dispatches taken so far in the sequence (0 = none taken); 13 = vid_seq5's resampler next
    int model;           // active model index while pos > 0
    int off;             // permanently off after a deviation in the middle of a sequence
    uint64_t w0;         // guest address of the start of the model's weight table in this sequence
    int pic;             // texture ID of the picture the first layer read (the engine's input)
    uint64_t frames, skipped, rs_frames;
    uint64_t wrs;        // GPU address of the resampler's weights this frame (storage buffer register 2 of 4f41ccf2)
    // DM_NDVE_ENGINE=check: the engine's network and resampler into images of their own beside the game's, compared texel by texel (ndve_compare)
    id<MTLTexture> shadow, shadow_rs, game_out, game_rs;   // the engine's network output and resampled picture; the game's, to compare once its dispatch has run
    id<MTLBuffer> cnt;   // check, per picture (16-byte stride): uint32 texels that differ, that differ by more than 1/255, the largest (1/1023)
    uint64_t chk_net, chk_rs;   // frames compared
} g_nd;
static int ndve_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NDVE_ENGINE", 1); return m; }   // on by default; 0 off, ab (DM_AB phases)
static int ndve_wino_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NDVE_WINO", 1); return m; }   // A4_hybrid Winograd F(2x2,3x3) on by default; 0 stock, ab (DM_AB phases)
// DM_NDVE_ENGINE=check: the game's dispatches run, and the engine computes the same frame beside them into images of its own, compared with the game's (logged every 300 frames)
static int ndve_check(void) { static int c = -1; if (c < 0) { const char *e = getenv("DM_NDVE_ENGINE"); c = e && !strcmp(e, "check"); if (c) MLOG("DM_NDVE_ENGINE=check: the game's movie network runs, and the host's beside it, compared"); } return c; }
static int ndve_index(NvShader *cs, int m, int from) { for (int i = from; i < k_ndve_m[m].n; i++) if (!strncmp(cs->key, k_ndve_m[m].keys[i], 16)) return i; return -1; }
// Pipelines and tensors, made once in the background; the game's dispatches run until they are ready
static void ndve_build(void) {
    int z = 0; if (!atomic_compare_exchange_strong(&g_nd.state, &z, 1)) return;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ @autoreleasepool {
        for (int m = 0; m < NDVE_NM; m++) if (!ndve_offsets(m)) { MLOG("[RED] NDVE engine: %s's layer table does not add up to the model's weights; the game's network runs", k_ndve_m[m].name); g_nd.state = -1; return; }
        NSError *e = nil; id<MTLLibrary> lib = host_lib("ndve_engine", &e);
        if (!lib) { MLOG("[RED] NDVE engine: no library (%s); the game's network runs", e.localizedDescription.UTF8String); g_nd.state = -1; return; }
        for (int k = 0; k < NK_N; k++) {
            id<MTLFunction> f = [lib newFunctionWithName:@(k_ndve_kern[k])];
            g_nd.ps[k] = f ? dev_cps(f, &e) : nil;
            if (!g_nd.ps[k]) { MLOG("[RED] NDVE engine: no pipeline for %s; the game's network runs", k_ndve_kern[k]); g_nd.state = -1; return; }
        }
        for (int k = 0; k < NWK_N; k++) {
            id<MTLFunction> f = [lib newFunctionWithName:@(k_ndve_wkern[k])];
            g_nd.wps[k] = f ? dev_cps(f, &e) : nil;
            if (!g_nd.wps[k]) { MLOG("[RED] NDVE engine: no pipeline for %s; the game's network runs", k_ndve_wkern[k]); g_nd.state = -1; return; }
        }
        uint32_t woff = 0;
        for (int i = 0; i < NDVE_L; i++) g_ndve_woff[i] = UINT32_MAX;
        for (int i = 0; i < NDVE_NL; i++) {
            const ndve_layer *L = &k_ndve_l[i];
            if (L->layer < 1) continue;
            const int *sh = k_ndve_shape[L->k];
            if (sh[0] == 9) { g_ndve_woff[L->layer - 1] = woff; woff += (uint32_t)(16 * sh[1] * sh[2] * 2); }
        }
        g_ndve_wbytes = woff;
        g_nd.wino_w = [g_dev newBufferWithLength:g_ndve_wbytes options:MTLResourceStorageModePrivate]; res_add(g_nd.wino_w);
        id<MTLCommandBuffer> cb = [[g_dev newCommandQueue] commandBuffer]; id<MTLBlitCommandEncoder> be = [cb blitCommandEncoder];
        for (int i = 0; i < NT_N; i++) {   // private, zeroed once: the borders stay zero (the kernels write interiors only)
            size_t n = (size_t)(k_ndve_t[i][0] + 2) * (k_ndve_t[i][1] + 2 + 16) * k_ndve_t[i][2] * 2;
            g_nd.t[i] = [g_dev newBufferWithLength:n options:MTLResourceStorageModePrivate];
            [be fillBuffer:g_nd.t[i] range:NSMakeRange(0, n) value:0];
        }
        [be endEncoding]; [cb commit]; [cb waitUntilCompleted];
        for (int i = 0; i < NT_N; i++) res_add(g_nd.t[i]);
        g_nd.luma = [g_dev newBufferWithLength:1920 * 1080 * 2 options:MTLResourceStorageModePrivate]; res_add(g_nd.luma);
        g_nd.args = [g_dev newBufferWithLength:256 * NDVE_NL options:MTLResourceStorageModeShared]; res_add(g_nd.args);
        g_nd.wargs = [g_dev newBufferWithLength:256 * (NDVE_NL + 3) options:MTLResourceStorageModeShared]; res_add(g_nd.wargs);
        for (int i = 0; i < NDVE_NL; i++) {
            const ndve_layer *L = &k_ndve_l[i]; const int *T = k_ndve_t[L->in >= 0 ? L->in : NT_X0]; ndve_args a = {960, 540, 0, 0};
            if (L->k != NK_PACK) {
                const int down = L->k == NK_D16 || L->k == NK_D32;   // a.W, a.H: the output's size, the input's for the transposed convolutions
                a.W = (uint32_t)(down ? T[0] / 2 : T[0]); a.H = (uint32_t)(down ? T[1] / 2 : T[1]);
                a.tiles_x = a.W / 8; a.tiles_y = (a.H + k_ndve_ry[L->k] - 1) / k_ndve_ry[L->k];
            }
            memcpy((uint8_t *)g_nd.args.contents + 256 * i, &a, sizeof a);
            if (k_ndve_shape[L->k][0] == 9) {
                const uint32_t rt = (L->k == NK_C64) ? 1u : 2u, th = 4u * rt;
                ndve_args wa = {(uint32_t)T[0], (uint32_t)T[1], ((uint32_t)T[0] + 31u) / 32u, ((uint32_t)T[1] + th - 1u) / th};
                memcpy((uint8_t *)g_nd.wargs.contents + 256 * i, &wa, sizeof wa);
            }
        }
        static const ndve_wino_xargs k_xargs[3] = {{16, 16}, {32, 32}, {64, 64}};
        for (int i = 0; i < 3; i++) memcpy((uint8_t *)g_nd.wargs.contents + 256 * (NDVE_NL + i), &k_xargs[i], sizeof k_xargs[i]);
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxBufferBindCount = 6; ad.maxTextureBindCount = 3;
        g_nd.at = rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]);
        if (!g_nd.at) { MLOG("[RED] NDVE engine: no argument table; the game's network runs"); g_nd.state = -1; return; }
        g_nd.state = 2;
        const int wm = ndve_wino_mode();
        MLOG("NDVE engine ready: nn::ndve's movie networks (vid_seq5, rouleau_resource-legacy, RouleauForCinematics-vid_seq_2) run as the host's kernels (DM_NDVE_ENGINE=0 runs the game's; DM_NDVE_WINO=%s)",
             wm == 0 ? "0" : wm == 1 ? "1" : "ab");
    } });
}
static int ndve_fail(NvShader *cs, const char *why) {
    if (g_nd.pos > 0 && g_nd.pos < NDVE_L) { g_nd.off = 1; MLOG("[RED] NDVE engine: %s at %s after %d of the network's dispatches were skipped; the engine is off from now on (this frame's movie picture is not updated)", why, cs->key, g_nd.pos); }
    else { static int once; if (!once++) MLOG("NDVE engine: %s at %s; the game's network runs (logged once)", why, cs->key); }
    g_nd.pos = 0; return 0;
}
// The image (img) or texture (tex) binding of a stage-5 reflection entry, or nil; *id_out (when given) its texture ID
static id<MTLTexture> ndve_tex_id(NvShader *cs, int kind, int reg, int *id_out) {
    for (int i = 0; i < cs->rf.nb; i++) {
        const nvn_rbind *b = &cs->rf.b[i]; if (b->kind != kind || b->reg != reg) continue;
        int tid = kind == NVN_RB_TEX ? bound_tex_id(bound_tex(5, b->reg)) : b->reg < 32 ? bound_tex_id(bound_img(5, b->reg)) : -1;
        id<MTLTexture> t = nil; uint64_t rid = 0; int real = 0;
        os_unfair_lock_lock(&g_rmu);
        if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok) { if (kind == NVN_RB_IMG) { t = img_binding(tid, b, &rid, &real); if (!real) t = nil; } else t = tex_by_id(tid); }
        os_unfair_lock_unlock(&g_rmu);
        if (id_out) *id_out = tid;
        return t;
    }
    return nil;
}
static id<MTLTexture> ndve_tex(NvShader *cs, int kind, int reg) { return ndve_tex_id(cs, kind, reg, NULL); }
// Fast 64-sample fingerprint of a CPU-accessible weight table (detects in-place CPU overwrites of w0 without changing pool/address)
static uint64_t ndve_weight_hash(const uint8_t *p, uint32_t bytes) {
    uint64_t h = 14695981039346656037ull ^ bytes;
    if (bytes < 8) return h;
    const uint32_t span = bytes - 8;
    for (uint32_t i = 0; i < 64; i++) {
        uint64_t v = 0; memcpy(&v, p + (uint64_t)span * i / 63u, sizeof v);
        h = (h ^ v) * 1099511628211ull;
    }
    return h;
}
// The network: stock 13 kernels or A4_hybrid Winograd 12 kernels (DM_NDVE_WINO=1) in one compute encoder, ordered by barriers; input = the picture the last layer reads, output = the image it writes
static void ndve_encode(id<MTLTexture> rgba, id<MTLTexture> out, void *wb, uint64_t wo, uint64_t wgpu, int m, int wino) {
    rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    id<MTL4ComputeCommandEncoder> ce = (id<MTL4ComputeCommandEncoder>)enc_c_begin();   // waits for the work before it (queue barrier)
    [ce setArgumentTable:g_nd.at];
    id<MTL4ArgumentTable> at = g_nd.at;
    if (wino) {
        const uint64_t fcur = atomic_load_explicit(&g_fence, memory_order_relaxed);
        const uint64_t pgen = pool_gen_cur(), sgen = nvn_sparse_gen();
        const ndve_model *M = &k_ndve_m[m];
        const int sub_dirty = pend_hits(g_nd.w0, M->wbytes) || g_sbw_over || sbw_hits(g_nd.w0, g_nd.w0 + M->wbytes);
        const int live_gpu = sub_dirty || gw_live(g_nd.w0, g_nd.w0 + M->wbytes);
        id<MTLBuffer> wbuf = (__bridge id<MTLBuffer>)wb;
        const int cpu_ok = !live_gpu && wbuf && wbuf.storageMode != MTLStorageModePrivate && wbuf.contents && wo + M->wbytes <= wbuf.length;
        // Ascension has no historical GPU-write fence query. Only reuse the transform
        // when the current weights are CPU-readable, idle and hash-identical.
        const uint64_t whash = cpu_ok ? ndve_weight_hash((const uint8_t *)wbuf.contents + wo, M->wbytes) : 0;
        if (!g_nd.wino_valid || g_nd.wino_w0 != g_nd.w0 || g_nd.wino_wgpu != wgpu || g_nd.wino_model != m ||
            g_nd.wino_pgen != pgen || g_nd.wino_sgen != sgen || !cpu_ok ||
            (cpu_ok && (!g_nd.wino_hash_valid || g_nd.wino_hash != whash))) {
            [ce setComputePipelineState:g_nd.wps[NWK_XFORM]];
            for (int i = 0; i < NDVE_NL; i++) {
                const ndve_layer *L = &k_ndve_l[i];
                if (L->layer < 1 || g_ndve_woff[L->layer - 1] == UINT32_MAX) continue;
                const int *sh = k_ndve_shape[L->k];
                const int xslot = sh[1] == 16 ? 0 : sh[1] == 32 ? 1 : 2;
                at_addr(at, wgpu + g_ndve_w[m][L->layer - 1], 0, "NDVE wino xform table slot", 0);
                at_addr(at, g_nd.wino_w.gpuAddress + g_ndve_woff[L->layer - 1], 1, "NDVE wino xform table slot", 0);
                at_addr(at, g_nd.wargs.gpuAddress + 256 * (NDVE_NL + xslot), 2, "NDVE wino xform table slot", 0);
                [ce dispatchThreadgroups:MTLSizeMake(((uint32_t)(sh[1] * sh[2]) + 63u) / 64u, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
            }
            [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:resource_vis()];
            g_nd.wino_valid = 1; g_nd.wino_w0 = g_nd.w0; g_nd.wino_wgpu = wgpu; g_nd.wino_model = m;
            g_nd.wino_pgen = pgen; g_nd.wino_sgen = sgen; g_nd.wino_fence = fcur;
            g_nd.wino_hash = whash; g_nd.wino_hash_valid = cpu_ok;
        }
        for (int i = 1; i < NDVE_NL; i++) {
            const ndve_layer *L = &k_ndve_l[i];
            if (i > 1) [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:resource_vis()];
            if (k_ndve_shape[L->k][0] == 9) {
                const int wk = L->layer == 1 ? NWK_IN : L->k == NK_C16 ? NWK_W16 : L->k == NK_C32 ? NWK_W32 : L->k == NK_C64 ? NWK_W64 : NWK_OUT;
                [ce setComputePipelineState:g_nd.wps[wk]];
                if (L->layer != 1) at_addr(at, g_nd.t[L->in].gpuAddress, 0, "NDVE network table slot", 0);
                if (L->out >= 0) at_addr(at, g_nd.t[L->out].gpuAddress, 1, "NDVE network table slot", 0);
                at_addr(at, g_nd.wino_w.gpuAddress + g_ndve_woff[L->layer - 1], 2, "NDVE network table slot", 0);
                at_addr(at, wgpu + g_ndve_b[m][L->layer - 1], 3, "NDVE network table slot", 0);
                at_addr(at, g_nd.wargs.gpuAddress + 256 * i, 4, "NDVE network table slot", 0);
                if (L->layer == 1) [at setTexture:rgba.gpuResourceID atIndex:0];
                else if (L->k == NK_OUT) { [at setTexture:rgba.gpuResourceID atIndex:0]; [at setTexture:out.gpuResourceID atIndex:1]; }
                const ndve_args *wa = (const ndve_args *)((uint8_t *)g_nd.wargs.contents + 256 * i);
                [ce dispatchThreadgroups:MTLSizeMake(wa->tiles_x * wa->tiles_y, 1, 1) threadsPerThreadgroup:MTLSizeMake(128, 1, 1)];
            } else {
                [ce setComputePipelineState:g_nd.ps[L->k]];
                at_addr(at, g_nd.args.gpuAddress + 256 * i, 4, "NDVE network table slot", 0);
                const ndve_args *a = (const ndve_args *)((uint8_t *)g_nd.args.contents + 256 * i);
                at_addr(at, g_nd.t[L->in].gpuAddress, 0, "NDVE network table slot", 0);
                if (L->out >= 0) at_addr(at, g_nd.t[L->out].gpuAddress, 1, "NDVE network table slot", 0);
                at_addr(at, wgpu + g_ndve_w[m][L->layer - 1], 2, "NDVE network table slot", 0);
                at_addr(at, wgpu + g_ndve_b[m][L->layer - 1], 3, "NDVE network table slot", 0);
                if (L->skip >= 0) at_addr(at, g_nd.t[L->skip].gpuAddress, 5, "NDVE network table slot", 0);
                uint32_t groups = (a->tiles_x * a->tiles_y + 3) / 4;
                [ce dispatchThreadgroups:MTLSizeMake(groups, 1, 1) threadsPerThreadgroup:MTLSizeMake(128, 1, 1)];
            }
        }
    } else {
        for (int i = 0; i < NDVE_NL; i++) {
            const ndve_layer *L = &k_ndve_l[i];
            if (i) [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:resource_vis()];
            [ce setComputePipelineState:g_nd.ps[L->k]];
            at_addr(at, g_nd.args.gpuAddress + 256 * i, 4, "NDVE network table slot", 0);
            const ndve_args *a = (const ndve_args *)((uint8_t *)g_nd.args.contents + 256 * i);
            if (L->k == NK_PACK) {
                [at setTexture:rgba.gpuResourceID atIndex:0]; at_addr(at, g_nd.t[L->out].gpuAddress, 1, "NDVE network table slot", 0);
                [ce dispatchThreadgroups:MTLSizeMake((960 + 31) / 32, (540 + 3) / 4, 1) threadsPerThreadgroup:MTLSizeMake(32, 4, 1)];
                continue;
            }
            at_addr(at, g_nd.t[L->in].gpuAddress, 0, "NDVE network table slot", 0);
            if (L->out >= 0) at_addr(at, g_nd.t[L->out].gpuAddress, 1, "NDVE network table slot", 0);
            at_addr(at, wgpu + g_ndve_w[m][L->layer - 1], 2, "NDVE network table slot", 0); at_addr(at, wgpu + g_ndve_b[m][L->layer - 1], 3, "NDVE network table slot", 0);
            if (L->skip >= 0) at_addr(at, g_nd.t[L->skip].gpuAddress, 5, "NDVE network table slot", 0);
            if (L->k == NK_OUT) { [at setTexture:rgba.gpuResourceID atIndex:0]; [at setTexture:out.gpuResourceID atIndex:1]; }
            const int staged = L->k == NK_C16 || L->k == NK_C32 || L->k == NK_C64;   // conv3s_*: a threadgroup = 32 x RY outputs
            uint32_t groups = staged ? (a->W + 31) / 32 * a->tiles_y : (a->tiles_x * a->tiles_y + 3) / 4;
            [ce dispatchThreadgroups:MTLSizeMake(groups, 1, 1) threadsPerThreadgroup:MTLSizeMake(128, 1, 1)];
        }
    }
    [ce barrierAfterStages:MTLStageDispatch | MTLStageBlit beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];   // what follows waits for the image
    enc_c_end(ce);
    args_dirty_all();
}
// The resampler 4f41ccf2: luma pre-pass, then one SIMD-group an 8x8 output block
static int ndve_resample(NvShader *cs, id<MTLTexture> into) {
    id<MTLTexture> pic = ndve_tex(cs, NVN_RB_TEX, 0), dith = ndve_tex(cs, NVN_RB_TEX, 3), out = ndve_tex(cs, NVN_RB_IMG, 1);
    const int32_t *c = (const int32_t *)S.push[1];
    if (!pic || !dith || !out || pic.width != 1920 || pic.height != 1080 || pic.pixelFormat != MTLPixelFormatRGB10A2Unorm || dith.width != 512 || dith.height != 512 ||
        out.width != 2560 || out.height != 1440 || out.pixelFormat != MTLPixelFormatRGBA8Unorm || out.textureType != MTLTextureType2D ||
        c[0] || c[1] || c[2] != 1919 || c[3] != 1079 || c[4] || c[5] || c[6] != 2559 || c[7] != 1439 || c[20] != 1) {
        static int once; if (!once++) MLOG("NDVE engine: the resampler's bindings or constants are not the model's (2560x1440 RGBA8 from 1920x1080, dither on); the game's resampler runs (logged once)");
        return 0;
    }
    __strong id<MTLBuffer> cb = nil; size_t co = arena_alloc(256, &cb); memcpy((uint8_t *)cb.contents + co, S.push[1], 96);
    rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    id<MTL4ComputeCommandEncoder> ce = (id<MTL4ComputeCommandEncoder>)enc_c_begin();
    id<MTL4ArgumentTable> at = g_nd.at; [ce setArgumentTable:at];
    [ce setComputePipelineState:g_nd.ps[NK_LUMA]]; [at setTexture:pic.gpuResourceID atIndex:0]; at_addr(at, g_nd.luma.gpuAddress, 1, "NDVE resampler table slot", 0);
    [ce dispatchThreadgroups:MTLSizeMake(60, 135, 1) threadsPerThreadgroup:MTLSizeMake(32, 8, 1)];
    [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:resource_vis()];
    [ce setComputePipelineState:g_nd.ps[NK_RS]];
    at_addr(at, g_nd.luma.gpuAddress, 0, "NDVE resampler table slot", 0); at_addr(at, g_nd.wrs, 2, "NDVE resampler table slot", 0); at_addr(at, cb.gpuAddress + co, 3, "NDVE resampler table slot", 0);
    if (into) g_nd.game_rs = out;
    [at setTexture:pic.gpuResourceID atIndex:0]; [at setTexture:dith.gpuResourceID atIndex:1]; [at setTexture:(into ? into : out).gpuResourceID atIndex:2];
    [ce dispatchThreadgroups:MTLSizeMake(80, 180, 1) threadsPerThreadgroup:MTLSizeMake(128, 1, 1)];
    [ce barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    enc_c_end(ce);
    args_dirty_all();
    return 1;
}
// DM_NDVE_ENGINE=check: an image of the engine's own like the game's, made once
static id<MTLTexture> ndve_shadow(id<MTLTexture> like) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:like.pixelFormat width:like.width height:like.height mipmapped:NO];
    d.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite; d.storageMode = MTLStorageModePrivate;
    id<MTLTexture> t = [g_dev newTextureWithDescriptor:d]; res_add(t); return t;
}
// DM_NDVE_ENGINE=check: the game's image a against the engine's b, into counters slot (0 network, 1 resampler); every 300 frames the window's counters are copied and
// cleared on the GPU, then logged on submission completion: texels that differ at all, those that differ by more than 1/255 in a component (red when any), and the largest
static void ndve_compare(id<MTLTexture> a, id<MTLTexture> b, int slot) {
    if (!g_nd.cnt) { g_nd.cnt = [g_dev newBufferWithLength:32 options:MTLResourceStorageModeShared]; memset(g_nd.cnt.contents, 0, 32); res_add(g_nd.cnt); }
    rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    id<MTL4ComputeCommandEncoder> ce = (id<MTL4ComputeCommandEncoder>)enc_c_begin();
    id<MTL4ArgumentTable> at = g_nd.at; [ce setArgumentTable:at];
    [ce setComputePipelineState:g_nd.ps[NK_CMP]]; [at setTexture:a.gpuResourceID atIndex:0]; [at setTexture:b.gpuResourceID atIndex:1];
    at_addr(at, g_nd.cnt.gpuAddress + 16 * slot, 1, "NDVE compare table slot", 0);
    [ce dispatchThreadgroups:MTLSizeMake((a.width + 15) / 16, (a.height + 15) / 16, 1) threadsPerThreadgroup:MTLSizeMake(16, 16, 1)];
    uint64_t *n = slot ? &g_nd.chk_rs : &g_nd.chk_net;
    if (++*n % 300 == 0) {
        id<MTLBuffer> snap = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        if (snap) {
            res_add(snap); res_commit();
            [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageBlit visibilityOptions:resource_vis()];
            [ce copyFromBuffer:g_nd.cnt sourceOffset:16 * slot toBuffer:snap destinationOffset:0 size:16];
            [ce barrierAfterEncoderStages:MTLStageBlit beforeEncoderStages:MTLStageBlit visibilityOptions:resource_vis()];
            [ce fillBuffer:g_nd.cnt range:NSMakeRange(16 * slot, 16) value:0];
            uint64_t frames = *n; NSUInteger w = a.width, h = a.height;
            [g_commit_blocks addObject:^{
                const uint32_t *c = (const uint32_t *)snap.contents;
                MLOG("%sNDVE engine check, %s, %llu frames compared: of the last 300, %u texels of the engine's %lux%lu differ from the game's, %u by more than 1/255 (largest %u/1023)",
                     c[1] ? "[RED] " : "", slot ? "resampler" : "network", (unsigned long long)frames, c[0], (unsigned long)w, (unsigned long)h, c[1], c[2]);
                res_remove(snap);
            }];
        }
    }
    [ce barrierAfterStages:MTLStageDispatch | MTLStageBlit beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    enc_c_end(ce);
    args_dirty_all();
}
// The model and the position among its keys of a dispatch the engine looks at, as model * 16 + position; -1 for any other shader
static int ndve_dispatch_index(NvShader *cs) {
    const int chk = ndve_check();
    if ((!ndve_mode() && !chk) || g_nd.off) return -1;
    for (int m = 0; m < NDVE_NM; m++) { const int i = ndve_index(cs, m, 0); if (i >= 0) return m * 16 + i; }
    return -1;
}
// 1 when the dispatch was taken (skipped or replaced by the engine), 0 to run it
static int ndve_engine_dispatch(NvShader *cs, int mi) {
    const int m = mi >> 4, i = mi & 15; const ndve_model *M = &k_ndve_m[m];
    const int chk = ndve_check();
    if (g_nd.state == 0) ndve_build();
    if (!chk && !g_nd.pos && !sw_on(ndve_mode())) return 0;   // an A/B phase changes only between sequences
    if (i == M->colour) {   // the colour conversion runs; a new frame's sequence may start. Under check, the game's resampled picture of the last frame is there now
        if (chk && g_nd.game_rs && g_nd.state == 2) ndve_compare(g_nd.game_rs, g_nd.shadow_rs, 1);
        g_nd.game_rs = nil; g_nd.pos = 0; return 0;
    }
    if (i == M->resampler) {   // the resampler: by the engine right after the engine's network, else the game's
        int take = g_nd.pos == 13 && g_nd.model == m;
        g_nd.pos = 0;
        if (!take) return 0;
        if (chk && g_nd.game_out) { ndve_compare(g_nd.game_out, g_nd.shadow, 0); g_nd.game_out = nil; }   // the game's network has run: its image against the engine's
        const p_bind_buf *w = &S.ssbo[5][2]; void *wb = NULL; uint64_t wo = 0;
        if (!w->addr || w->size < 0x3000 || !mtl_gpu_addr(w->addr, 0x3000, &wb, &wo, &g_nd.wrs)) { static int once; if (!once++) MLOG("NDVE engine: the resampler's weights are not bound; the game's resampler runs"); return 0; }
        if (chk && !g_nd.shadow_rs) { id<MTLTexture> o = ndve_tex(cs, NVN_RB_IMG, 1); if (o) g_nd.shadow_rs = ndve_shadow(o); }
        if (!ndve_resample(cs, chk ? g_nd.shadow_rs : nil)) return 0;
        if (!g_nd.rs_frames++) MLOG("NDVE engine: first movie frame resampled by the engine");
        return !chk;
    }
    // dispatch i of the sequence: the keys repeat (the two 3x3 convolutions of a level, a model's across levels), so position decides
    if (g_nd.pos == 0) {
        // a model whose resampler is the game's: the game's image of the last frame is there now, against the engine's
        if (chk && g_nd.game_out && g_nd.state == 2 && i == M->first) { ndve_compare(g_nd.game_out, g_nd.shadow, 0); g_nd.game_out = nil; }
        if (i != M->first) return 0;
        if (g_nd.state != 2) return 0;
        g_nd.model = m;
    } else if (g_nd.model != m || g_nd.pos >= NDVE_L || ndve_index(cs, m, g_nd.pos + M->first) != g_nd.pos + M->first) return ndve_fail(cs, "a dispatch out of the network's order");
    const int p = g_nd.pos + 1;   // 1 to 12: the network dispatch, as k_ndve_l numbers them
    const p_bind_buf *w = &S.ssbo[5][2], *b = &S.ssbo[5][3];
    if (p == 1) {   // the first layer: its weights place the others, its picture is the engine's input
        if (!ndve_tex_id(cs, NVN_RB_TEX, 1, &g_nd.pic)) return ndve_fail(cs, "the first layer reads no picture");
        if (w->addr < g_ndve_w[m][0]) return ndve_fail(cs, "weights or biases not where the model's layers put them");
        g_nd.w0 = w->addr - g_ndve_w[m][0];
    }
    if (w->addr != g_nd.w0 + g_ndve_w[m][p - 1] || b->addr != g_nd.w0 + g_ndve_b[m][p - 1] || !w->size || !b->size) return ndve_fail(cs, "weights or biases not where the model's layers put them");
    if (p < NDVE_L) { g_nd.pos = p; g_nd.skipped += !chk; return !chk; }
    // the last layer: the whole network now
    int rgba_id = 0;
    id<MTLTexture> rgba = ndve_tex_id(cs, NVN_RB_TEX, 4, &rgba_id), out = ndve_tex(cs, NVN_RB_IMG, 0);
    void *wb = NULL; uint64_t wo = 0, wgpu = 0;
    if (!rgba || !out || rgba.width != 1920 || rgba.height != 1080 || out.width != 1920 || out.height != 1080 || rgba.pixelFormat != M->pic_fmt ||
        out.pixelFormat != M->out_fmt || rgba.textureType != MTLTextureType2D || out.textureType != MTLTextureType2D) {
        MLOG("NDVE engine: %s: picture %lux%lu format %lu, image %lux%lu format %lu", M->name, rgba ? (unsigned long)rgba.width : 0, rgba ? (unsigned long)rgba.height : 0,
             rgba ? (unsigned long)rgba.pixelFormat : 0, out ? (unsigned long)out.width : 0, out ? (unsigned long)out.height : 0, out ? (unsigned long)out.pixelFormat : 0);
        return ndve_fail(cs, "the picture or the image is not the model's 1920x1080 pair");
    }
    if (rgba_id != g_nd.pic) return ndve_fail(cs, "the picture added to the network's output is not the one its first layer read");
    if (!mtl_gpu_addr(g_nd.w0, M->wbytes, &wb, &wo, &wgpu)) return ndve_fail(cs, "the weight table is in no memory pool");
    if (chk && !g_nd.shadow) g_nd.shadow = ndve_shadow(out);
    const int wino = sw_on(ndve_wino_mode()) != 0;
    ndve_encode(rgba, chk ? g_nd.shadow : out, wb, wo, wgpu, m, wino);
    if (chk) g_nd.game_out = out;   // compared once the game's last layer has written it: at the resampler, or at the next frame's first layer
    g_nd.pos = M->resampler >= 0 ? 13 : 0;   // the resampler next, or the sequence is over
    if (!g_nd.frames++) MLOG("NDVE engine: first movie frame of %s by the engine (%s, %llu dispatches skipped)", M->name, wino ? "winograd" : "stock", (unsigned long long)g_nd.skipped);
    return !chk;
}
