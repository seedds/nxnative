// ---------- Frame generation (DM_FRAMEGEN) ----------
// A game held at 30 fps on a 60 Hz display link shows each frame for two ticks. With DM_FRAMEGEN=1 (the launcher's Frame generation, offered with the 30 fps frame rate) the
// second tick shows a frame of its own: between each present snapshot and the previous one, the host synthesizes the halfway picture into the snapshot slot's gen texture on
// g_q4 (in the same command buffer as the snapshot copy) via fgwarp.metal (5-level quarter-res luma pyramid, coarse-to-fine block matching with still-HUD pinning, 2x2 motion
// selection, 3-frame pixel-still HUD preservation, and Catmull-Rom bidirectional warp with newer-frame fine-detail transfer). The display link shows the generated frame on the
// present's first tick and the present's own picture half the hold later (g_fg_owe). Present snapshots are turned on automatically with a ring of at least 3, and each slot is
// freed once the present after its own has been taken (snap_slot_free).
//
// Included by nvn_mtl.m right after g_snap[] declarations and before snap_take.

static int g_fg_mode = -1, g_fg_apple;
static id<MTL4FXFrameInterpolator> g_fi, g_fi_pin[SNAP_MAX];
static id<MTL4Compiler> g_fi_comp;
static id<MTLTexture> g_fi_depth;
static int g_fi_clear;
static uint64_t g_fi_seq;
static double g_fi_period;
// Limit the experiment to native fixed 120 Hz timing. No virtual cadence on
// 144/165 Hz screens, and no automatic 120 Hz request for other game targets.
static int mc_fg_screen(void) {
    const char *link = getenv("DM_PRESENT_LINK");
    if (link && atoi(link) != 2) return 0;
    return nvn_fg_120_screen(mtl_fps_target(), front_screen_capable_fps(),
                             front_screen_max_fps(), front_screen_variable_refresh());
}

static int mc_fg_period(double period, int rate, double tick) {
    return mc_fg_screen() && nvn_fg_120_period(period, rate, tick);
}

static int fg_requested(void) {
    if (g_fg_mode >= 0) return g_fg_mode;
    const char *e = getenv("DM_FRAMEGEN"); int v = e && atoi(e) > 0;
    int sup = g_q4 != nil;
    [[NSUserDefaults standardUserDefaults] setBool:!sup forKey:@"dm.framegen.unsupported"];
    if (v && !sup) {
        MLOG("[RED] frame generation (DM_FRAMEGEN): this GPU lacks Metal 4; frames are shown as the game draws them");
        v = 0;
    } else if (v) {
        if (mc_title()) {
            g_fg_apple = [MTLFXFrameInterpolatorDescriptor supportsMetal4FX:g_dev];
            MLOG("MCSM: Apple interpolation %s, native velocity with camera fallback", g_fg_apple ? "enabled" : "unavailable");
            return g_fg_mode = g_fg_apple;
        }
        g_fg_apple = atoi(e) == 2 && [MTLFXFrameInterpolatorDescriptor supportsMetal4FX:g_dev];
        if (atoi(e) == 2 && !g_fg_apple) MLOG("frame generation: MetalFX interpolation unsupported, using nxnative");
        MLOG("frame generation: %s, 30 to 60 or 60 to 120 on a 120 Hz link", g_fg_apple ? "Apple MetalFX requested" : "nxnative");
    }
    return g_fg_mode = v;
}

static int fg_on(void) {
    return fg_requested() && (!mc_title() || (mc_temporal() && mc_fg_screen()));
}

// Formats compute shaders can write directly (shader write; sRGB swapchains are normalized to their non-sRGB storage format in snap_take via present_raw_src).
static int fg_write_fmt(MTLPixelFormat f) {
    return f == MTLPixelFormatRGBA8Unorm || f == MTLPixelFormatBGRA8Unorm || f == MTLPixelFormatRGBA16Float ||
           f == MTLPixelFormatRGB10A2Unorm || f == MTLPixelFormatBGR10A2Unorm || f == MTLPixelFormatRG11B10Float || f == MTLPixelFormatRGBA32Float;
}

// Optional fixed scale factor (0.5..1.0) applied to snapshot and generated picture size (0 = use shown size).
static double fg_fixed_scale(void) {
    static double v = -1; if (v >= 0) return v;
    const char *e = getenv("DM_FRAMEGEN_SCALE"); double x = e && *e ? atof(e) : 0;
    v = !(e && *e) ? 0 : (x >= 0.5 && x <= 1.0 ? x : 1.0);
    if (e && *e && v != x) MLOG("[RED] DM_FRAMEGEN_SCALE=%s: 0.5 to 1; using %.2f", e, v);
    if (v) MLOG("frame generation: snapshot and generated frames scaled to %.2f of shown size (DM_FRAMEGEN_SCALE)", v);
    return v;
}

// Timing and statistics state
static id<MTL4CounterHeap> g_fg_heap;
static id<MTLBuffer> g_fg_tsbuf;   // 8 bytes: 4-byte copy around timestamp writes (a timestamp in an empty encoder reads 0)
static double g_fg_gpu_last;
static uint64_t g_fg_seq;
static int g_fg_warm;
static uint64_t g_fg_made, g_fg_resets;

static void fg_ensure_heap(void) {
    if (g_fg_heap) return;
    NSError *err = nil;
    MTL4CounterHeapDescriptor *hd = [MTL4CounterHeapDescriptor new];
    hd.type = MTL4CounterHeapTypeTimestamp; hd.count = 2 * SNAP_MAX;
    g_fg_heap = [g_dev newCounterHeapWithDescriptor:hd error:&err];
    g_fg_tsbuf = [g_dev newBufferWithLength:8 options:MTLResourceStorageModePrivate];
    if (g_fg_tsbuf) snap_res_add(g_fg_tsbuf);
    if (!g_fg_heap || !g_fg_tsbuf) {
        MLOG("frame generation: no timestamp heap (%s): GPU time not logged", err.description.UTF8String);
        g_fg_heap = nil;
    }
}

static void fg_gpu_note(double s, NSUInteger w, NSUInteger h) {
    g_fg_gpu_last = s;
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER; static double v[600]; static int n;
    if (!(s > 0 && s < 1)) return;
    pthread_mutex_lock(&mu);
    v[n++] = s * 1e3;
    if (n == 600) {
        for (int i = 1; i < 600; i++) { double x = v[i]; int j = i - 1; while (j >= 0 && v[j] > x) { v[j + 1] = v[j]; j--; } v[j + 1] = x; }
        MLOG("frame generation: GPU time over 600 generated frames: p50 %.3f ms, p95 %.3f ms, max %.3f ms (%lux%lu)", v[299], v[569], v[599], (unsigned long)w, (unsigned long)h);
        n = 0;
    }
    pthread_mutex_unlock(&mu);
}

// ---------- Shown-size snapshot downscaler ----------
static int fg_shown_size(NSUInteger cw, NSUInteger ch, NSUInteger *tw, NSUInteger *th) {
    CAMetalLayer *layer = (__bridge CAMetalLayer *)front_metal_layer(); if (!layer || !cw || !ch) return 0;
    CGSize ds = layer.drawableSize; if (ds.width < 16 || ds.height < 16) return 0;
    double s = fmin(fmin(ds.width / cw, ds.height / ch), 1.0);
    double f = fg_fixed_scale();
    if (f > 0) s *= f;
    if (!(s < 0.95) || s < 0.25) return 0;
    *tw = MAX((NSUInteger)lround(cw * s), 16); *th = MAX((NSUInteger)lround(ch * s), 16); return 1;
}

static id<MTLRenderPipelineState> g_fg_scale_pso; static MTLPixelFormat g_fg_scale_fmt;
static id<MTL4ArgumentTable> g_fg_scale_args; static id<MTLSamplerState> g_fg_scale_samp;
static id<MTLBuffer> g_fg_uv[SNAP_MAX];

static int fg_scale(id<MTL4CommandBuffer> cb, int k, id<MTLTexture> src, id<MTLTexture> dst, const NSUInteger r[4]) {
    NSError *e = nil;
    if (!g_fg_scale_pso || g_fg_scale_fmt != dst.pixelFormat) {
        id<MTLLibrary> lib = host_lib("present", &e);
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        pd.vertexFunction = [lib newFunctionWithName:@"vs"]; pd.fragmentFunction = [lib newFunctionWithName:@"fs"];
        pd.colorAttachments[0].pixelFormat = dst.pixelFormat;
        g_fg_scale_pso = lib ? [g_dev newRenderPipelineStateWithDescriptor:pd error:&e] : nil; g_fg_scale_fmt = dst.pixelFormat;
        if (!g_fg_scale_pso) { RED_ONCE(184, "frame generation: no pipeline to copy at shown size (format %lu): %s", (unsigned long)dst.pixelFormat, e.description.UTF8String); return 0; }
    }
    if (!g_fg_scale_args) {
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxTextureBindCount = 1; ad.maxSamplerStateBindCount = 1; ad.maxBufferBindCount = 1;
        g_fg_scale_args = [g_dev newArgumentTableWithDescriptor:ad error:&e];
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new]; sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear; sd.supportArgumentBuffers = YES;
        g_fg_scale_samp = [g_dev newSamplerStateWithDescriptor:sd];
        if (!g_fg_scale_args || !g_fg_scale_samp) { RED_ONCE(184, "frame generation: no argument table to copy at shown size"); g_fg_scale_args = nil; return 0; }
    }
    if (!g_fg_uv[k]) {
        g_fg_uv[k] = [g_dev newBufferWithLength:sizeof(float) * PRESENT_UNIFORMS options:MTLResourceStorageModeShared];
        if (!g_fg_uv[k]) return 0;
        snap_res_add(g_fg_uv[k]);
    }
    float *uv = g_fg_uv[k].contents; float w = (float)src.width, h = (float)src.height;
    memset(uv, 0, sizeof(float) * PRESENT_UNIFORMS);
    uv[0] = r[0] / w; uv[1] = r[1] / h; uv[2] = r[2] / w; uv[3] = r[3] / h;
    uv[4] = (r[0] + 0.5f) / w; uv[5] = (r[1] + 0.5f) / h; uv[6] = (r[0] + r[2] - 0.5f) / w; uv[7] = (r[1] + r[3] - 0.5f) / h;
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.colorAttachments[0].texture = dst; rp.colorAttachments[0].loadAction = MTLLoadActionDontCare; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTL4RenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    if (!en) { RED_ONCE(184, "frame generation: no render encoder to copy at shown size"); return 0; }
    [en barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageFragment visibilityOptions:resource_vis()];
    [en setArgumentTable:g_fg_scale_args atStages:MTLRenderStageFragment];
    [g_fg_scale_args setTexture:src.gpuResourceID atIndex:0]; [g_fg_scale_args setSamplerState:g_fg_scale_samp.gpuResourceID atIndex:0]; [g_fg_scale_args setAddress:g_fg_uv[k].gpuAddress atIndex:0];
    [en setViewport:(MTLViewport){0, 0, dst.width, dst.height, 0, 1}]; [en setRenderPipelineState:g_fg_scale_pso];
    [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [en barrierAfterStages:MTLStageFragment beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    [en endEncoding];
    return 1;
}

// ---------- Host-side Catmull-Rom + detail-transfer frame synthesizer (fgwarp.metal) ----------
typedef struct { int32_t R, coarse, patch, sub; float lambda, zbias; int32_t gx, gy; } fgw_params;
enum { FGW_LUMA0, FGW_DOWN2, FGW_SEARCH, FGW_MEDIAN, FGW_CONF, FGW_PIN, FGW_PICK, FGW_INTERP };
static id<MTLComputePipelineState> g_fgw_ps[8]; static id<MTL4ArgumentTable> g_fgw_args; static int g_fgw_ok = -1;
static NSUInteger g_fgw_key[3], g_fgw_lw[FGW_LEVELS], g_fgw_lh[FGW_LEVELS];
static id<MTLTexture> g_fgw_mv[FGW_LEVELS], g_fgw_mvt, g_fgw_mvf, g_fgw_conf, g_fgw_mvp, g_fgw_msel;
static id<MTLBuffer> g_fgw_params[SNAP_MAX];   // per ring slot: 8 fgw_params structs (zero CPU/GPU race)
typedef struct { uint64_t ev; void *objs; } fgw_retire_ent;
static os_unfair_lock g_fgw_retire_lk = OS_UNFAIR_LOCK_INIT;
static fgw_retire_ent *g_fgw_retire;
static size_t g_fgw_retire_n, g_fgw_retire_cap;

// Retire completed scratch-texture sets from g_snap_res once g_snap_ev passes the last snapshot command buffer that could reference them.
static void fgw_retire_drain(void) {
    uint64_t done = g_snap_ev ? g_snap_ev.signaledValue : 0;
    NSMutableArray<id<MTLAllocation>> *rm = nil;
    os_unfair_lock_lock(&g_fgw_retire_lk);
    if (g_fgw_retire_n) {
        size_t keep = 0;
        for (size_t i = 0; i < g_fgw_retire_n; i++) {
            if (g_fgw_retire[i].ev && g_fgw_retire[i].ev > done) {
                g_fgw_retire[keep++] = g_fgw_retire[i];
                continue;
            }
            NSArray<id<MTLAllocation>> *a = CFBridgingRelease(g_fgw_retire[i].objs);
            if (!a) continue;
            if (!rm) rm = [NSMutableArray arrayWithCapacity:a.count];
            [rm addObjectsFromArray:a];
        }
        g_fgw_retire_n = keep;
    }
    os_unfair_lock_unlock(&g_fgw_retire_lk);
    if (rm.count) snap_res_remove_many(rm);
}

static void fgw_retire_cur(void) {
    NSMutableArray<id<MTLAllocation>> *old = nil;
    for (int l = 0; l < FGW_LEVELS; l++) {
        if (g_fgw_mv[l]) { if (!old) old = [NSMutableArray arrayWithCapacity:FGW_LEVELS + 5]; [old addObject:g_fgw_mv[l]]; g_fgw_mv[l] = nil; }
    }
    g_fi = nil; g_fi_seq = 0;
    if (g_fi_depth) { if (!old) old = [NSMutableArray array]; [old addObject:g_fi_depth]; g_fi_depth = nil; }
    __strong id<MTLTexture> *rest[5] = {&g_fgw_mvt, &g_fgw_mvf, &g_fgw_mvp, &g_fgw_conf, &g_fgw_msel};
    for (int i = 0; i < 5; i++) {
        if (*rest[i]) { if (!old) old = [NSMutableArray arrayWithCapacity:5]; [old addObject:*rest[i]]; *rest[i] = nil; }
    }
    if (!old.count) return;
    uint64_t ev = g_snap_v;
    if (!ev || (g_snap_ev && g_snap_ev.signaledValue >= ev)) {
        snap_res_remove_many(old);
        return;
    }
    os_unfair_lock_lock(&g_fgw_retire_lk);
    if (g_fgw_retire_n == g_fgw_retire_cap) {
        g_fgw_retire_cap = g_fgw_retire_cap ? g_fgw_retire_cap * 2 : 4;
        g_fgw_retire = realloc_or_die(g_fgw_retire, g_fgw_retire_cap * sizeof *g_fgw_retire, "frame generation scratch retirements");
    }
    g_fgw_retire[g_fgw_retire_n++] = (fgw_retire_ent){.ev = ev, .objs = (void *)CFBridgingRetain(old)};
    os_unfair_lock_unlock(&g_fgw_retire_lk);
}

static int fgw_init(void) {
    if (g_fgw_ok >= 0) return g_fgw_ok;
    NSError *err = nil; id<MTLLibrary> lib = host_lib("fgwarp", &err);
    static const char *const fn[8] = {"fgw_luma0", "fgw_down2", "fgw_search", "fgw_median", "fgw_conf", "fgw_pin", "fgw_pick", "fgw_interp"};
    for (int i = 0; i < 8; i++) {
        id<MTLFunction> f = lib ? [lib newFunctionWithName:@(fn[i])] : nil;
        g_fgw_ps[i] = f ? [g_dev newComputePipelineStateWithFunction:f error:&err] : nil;
        if (!g_fgw_ps[i]) { MLOG("[RED] frame generation: no %s pipeline (%s)", fn[i], err.description.UTF8String); return g_fgw_ok = 0; }
    }
    MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxTextureBindCount = 5; ad.maxBufferBindCount = 1;
    g_fgw_args = [g_dev newArgumentTableWithDescriptor:ad error:&err];
    if (!g_fgw_args) { MLOG("[RED] frame generation: no argument table (%s)", err.description.UTF8String); return g_fgw_ok = 0; }
    __unsafe_unretained id<MTLAllocation> added[SNAP_MAX];
    for (int i = 0; i < SNAP_MAX; i++) {
        g_fgw_params[i] = [g_dev newBufferWithLength:sizeof(fgw_params) * 8 options:MTLResourceStorageModeShared];
        if (!g_fgw_params[i]) { RED_ONCE(185, "frame generation: no parameter buffer"); return g_fgw_ok = 0; }
        added[i] = g_fgw_params[i];
    }
    snap_res_add_many(added, SNAP_MAX);
    fg_ensure_heap();
    return g_fgw_ok = 1;
}

static id<MTLTexture> fgw_tex(MTLPixelFormat f, NSUInteger w, NSUInteger h) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:w height:h mipmapped:NO];
    d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    return [g_dev newTextureWithDescriptor:d];
}

// The final swapchain has no camera depth. Use a single plane and the current-to-previous
// flow from fgw_pin. Keep each MetalFX object alive until its slot's GPU event completes.
static void fg_apple_prepare(id<MTLTexture> col) {
    if (!g_fg_apple || mc_temporal()) return;
    NSUInteger w = g_fgw_mvp.width, h = g_fgw_mvp.height;
    if (w < 16 || h < 16 || (col.pixelFormat != MTLPixelFormatRGBA8Unorm &&
        col.pixelFormat != MTLPixelFormatBGRA8Unorm && col.pixelFormat != MTLPixelFormatRGBA16Float)) {
        MLOG("frame generation: unsupported MetalFX size or format, using nxnative"); return;
    }
    NSError *error = nil;
    if (!g_fi_comp) g_fi_comp = [g_dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&error];
    MTLFXFrameInterpolatorDescriptor *d = [MTLFXFrameInterpolatorDescriptor new];
    d.inputWidth = w; d.inputHeight = h; d.outputWidth = col.width; d.outputHeight = col.height;
    d.colorTextureFormat = col.pixelFormat; d.outputTextureFormat = col.pixelFormat;
    d.depthTextureFormat = MTLPixelFormatDepth32Float; d.motionTextureFormat = MTLPixelFormatRG16Float;
    id<MTL4FXFrameInterpolator> fi = g_fi_comp ? [d newFrameInterpolatorWithDevice:g_dev compiler:g_fi_comp] : nil;
    if (!fi || (fi.colorTextureUsage & ~col.usage) || (fi.motionTextureUsage & ~g_fgw_mvp.usage)) {
        MLOG("frame generation: MetalFX creation or texture usage failed, using nxnative"); return;
    }
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:d.depthTextureFormat width:w height:h mipmapped:NO];
    td.usage = fi.depthTextureUsage | MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> depth = [g_dev newTextureWithDescriptor:td];
    if (!depth) { MLOG("frame generation: no MetalFX depth input, using nxnative"); return; }
    snap_res_add(depth); g_fi_depth = depth; g_fi_clear = 1; g_fi = fi;
    MLOG("frame generation: MTL4FXFrameInterpolator %lux%lu, estimated motion %lux%lu, flat depth",
        (unsigned long)col.width, (unsigned long)col.height, (unsigned long)w, (unsigned long)h);
}

static int fgw_for(id<MTLTexture> col) {
    if (!fgw_init()) return 0;
    if (!fg_write_fmt(col.pixelFormat)) {
        RED_ONCE(188, "frame generation: snapshot format %lu is not supported for synthesis; frames are shown as the game draws them", (unsigned long)col.pixelFormat);
        return 0;
    }
    NSUInteger key[3] = {col.pixelFormat, col.width, col.height};
    if (!memcmp(key, g_fgw_key, sizeof key)) return g_fgw_msel != nil;
    fgw_retire_cur();
    fgw_retire_drain();
    memcpy(g_fgw_key, key, sizeof key); g_fg_warm = 0;
    uint64_t t0 = now_ns();
    NSUInteger lw = MAX((col.width + 3) / 4, 1), lh = MAX((col.height + 3) / 4, 1);
    id<MTLTexture> mv[FGW_LEVELS];
    for (int l = 0; l < FGW_LEVELS; l++) {
        g_fgw_lw[l] = lw; g_fgw_lh[l] = lh;
        mv[l] = fgw_tex(MTLPixelFormatRG16Float, lw, lh);
        if (!mv[l]) { RED_ONCE(185, "frame generation: no motion textures"); return 0; }
        lw = MAX((lw + 1) / 2, 1); lh = MAX((lh + 1) / 2, 1);
    }
    int top = 0;
    while (top + 1 < FGW_LEVELS && g_fgw_lw[top + 1] >= 12 && g_fgw_lh[top + 1] >= 8) top++;
    id<MTLTexture> mvt = fgw_tex(MTLPixelFormatRG16Float, g_fgw_lw[top], g_fgw_lh[top]);
    id<MTLTexture> mvf = fgw_tex(MTLPixelFormatRG16Float, g_fgw_lw[0], g_fgw_lh[0]);
    id<MTLTexture> mvp = fgw_tex(MTLPixelFormatRG16Float, g_fgw_lw[0], g_fgw_lh[0]);
    id<MTLTexture> conf = fgw_tex(MTLPixelFormatR16Float, g_fgw_lw[0], g_fgw_lh[0]);
    id<MTLTexture> msel = fgw_tex(MTLPixelFormatRGBA32Float, MAX((col.width + 1) / 2, 1), MAX((col.height + 1) / 2, 1));
    if (!mvt || !mvf || !mvp || !conf || !msel) { RED_ONCE(185, "frame generation: no scratch textures"); return 0; }
    for (int l = 0; l < FGW_LEVELS; l++) g_fgw_mv[l] = mv[l];
    g_fgw_mvt = mvt; g_fgw_mvf = mvf; g_fgw_mvp = mvp; g_fgw_conf = conf; g_fgw_msel = msel;
    __unsafe_unretained id<MTLAllocation> added[FGW_LEVELS + 5];
    int n_added = 0;
    for (int l = 0; l < FGW_LEVELS; l++) added[n_added++] = g_fgw_mv[l];
    added[n_added++] = g_fgw_mvt; added[n_added++] = g_fgw_mvf; added[n_added++] = g_fgw_mvp; added[n_added++] = g_fgw_conf; added[n_added++] = g_fgw_msel;
    snap_res_add_many(added, n_added);
    fg_apple_prepare(col);
    MLOG("frame generation: synthesizer %lux%lu format %lu (motion %lux%lu, pick %lux%lu), ready in %.1f ms",
         (unsigned long)col.width, (unsigned long)col.height, (unsigned long)col.pixelFormat,
         (unsigned long)g_fgw_lw[0], (unsigned long)g_fgw_lh[0], (unsigned long)g_fgw_msel.width, (unsigned long)g_fgw_msel.height, (now_ns() - t0) / 1e6);
    return 1;
}

static void fgw_disp(id<MTL4ComputeCommandEncoder> ce, int ps, id<MTLTexture> t0, id<MTLTexture> t1, id<MTLTexture> t2, id<MTLTexture> t3, int slot, int pi, NSUInteger w, NSUInteger h) {
    [ce setComputePipelineState:g_fgw_ps[ps]];
    id<MTLTexture> t[4] = {t0, t1, t2, t3};
    for (int i = 0; i < 4; i++) if (t[i]) [g_fgw_args setTexture:t[i].gpuResourceID atIndex:(NSUInteger)i];
    if (pi >= 0) [g_fgw_args setAddress:g_fgw_params[slot].gpuAddress + sizeof(fgw_params) * (NSUInteger)pi atIndex:0];
    [ce setArgumentTable:g_fgw_args];
    [ce dispatchThreads:MTLSizeMake(w, h, 1) threadsPerThreadgroup:MTLSizeMake(16, 8, 1)];
    [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
}

static int fgw_pyramid(id<MTL4CommandBuffer> cb, int k, int write_start_ts) {
    id<MTLTexture> col = g_snap[k].tex;
    if (!fgw_for(col)) return 0;
    __unsafe_unretained id<MTLAllocation> added[FGW_LEVELS];
    int n_added = 0;
    for (int l = 0; l < FGW_LEVELS; l++) {
        id<MTLTexture> p = g_snap[k].pyr[l];
        if (!p || p.width != g_fgw_lw[l] || p.height != g_fgw_lh[l]) {
            g_snap[k].pyr_old[l] = p;
            p = fgw_tex(MTLPixelFormatR16Float, g_fgw_lw[l], g_fgw_lh[l]);
            if (!p) { g_snap[k].pyr[l] = nil; RED_ONCE(185, "frame generation: no pyramid texture"); return 0; }
            g_snap[k].pyr[l] = p;
            added[n_added++] = p;
        }
    }
    if (n_added) snap_res_add_many(added, n_added);
    id<MTL4ComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit | MTLStageDispatch visibilityOptions:resource_vis()];
    if (write_start_ts && g_fg_heap) { [ce copyFromBuffer:g_fg_tsbuf sourceOffset:0 toBuffer:g_fg_tsbuf destinationOffset:4 size:4]; [ce writeTimestampWithGranularity:MTL4TimestampGranularityPrecise intoHeap:g_fg_heap atIndex:2 * k]; }
    fgw_disp(ce, FGW_LUMA0, col, g_snap[k].pyr[0], nil, nil, k, -1, g_fgw_lw[0], g_fgw_lh[0]);
    for (int l = 1; l < FGW_LEVELS; l++) fgw_disp(ce, FGW_DOWN2, g_snap[k].pyr[l - 1], g_snap[k].pyr[l], nil, nil, k, -1, g_fgw_lw[l], g_fgw_lh[l]);
    [ce barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:MTL4VisibilityOptionDevice];
    [ce endEncoding];
    return 1;
}

#include "nvn_mc_temporal.inc"

static void fgw_encode(id<MTL4CommandBuffer> cb, int k, int pk, int timed, double period, int synth) {
    id<MTLTexture> col = g_snap[k].tex, prev = pk >= 0 ? g_snap[pk].tex : nil;
    if (!fgw_for(col)) return;
    int follows = prev && g_snap[pk].seq + 1 == g_snap[k].seq && prev.width == col.width && prev.height == col.height && prev.pixelFormat == col.pixelFormat &&
                  g_snap[k].pyr[0] && g_snap[pk].pyr[0] && g_snap[k].pyr[0].width == g_snap[pk].pyr[0].width && g_snap[k].pyr[0].height == g_snap[pk].pyr[0].height;
    if (!follows) { if (g_fg_warm) g_fg_resets++; g_fg_warm = 0; return; }
    if (synth && g_fi && g_fi_clear) {
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        rp.depthAttachment.texture = g_fi_depth;
        rp.depthAttachment.loadAction = MTLLoadActionClear; rp.depthAttachment.storeAction = MTLStoreActionStore;
        rp.depthAttachment.clearDepth = 0.5;
        id<MTL4RenderCommandEncoder> clear = [cb renderCommandEncoderWithDescriptor:rp];
        if (!clear) { g_fg_warm = 0; return; }
        [clear endEncoding]; g_fi_clear = 0;
    }
    id<MTLTexture> gen = g_snap[k].gen;
    MTLTextureUsage want_u = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    if (g_fi) want_u |= g_fi.outputTextureUsage;
    if (synth && (!gen || gen.width != col.width || gen.height != col.height || gen.pixelFormat != col.pixelFormat || (gen.usage & want_u) != want_u)) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:col.pixelFormat width:col.width height:col.height mipmapped:NO];
        d.storageMode = MTLStorageModePrivate; d.usage = want_u;
        g_snap[k].gen_old = gen;
        gen = [g_dev newTextureWithDescriptor:d]; if (!gen) { RED_ONCE(183, "frame generation: no output texture"); return; }
        snap_res_add(gen);
        if (!g_snap[k].gen_serial) { static _Atomic uint64_t n; g_snap[k].gen_serial = (1ull << 61) + (1ull << 40) + atomic_fetch_add(&n, 1) + 1; }
        serial_put(g_snap[k].gen_serial, gen); g_snap[k].gen = gen;
    }
    int top = 0;
    while (top + 1 < FGW_LEVELS && g_fgw_lw[top + 1] >= 12 && g_fgw_lh[top + 1] >= 8) top++;
    int r_top = (int)MIN(4, MAX((int)g_fgw_lw[top] / 4, 2));
    fgw_params *pp = g_fgw_params[k].contents;
    for (int l = top; l >= 0; l--) {
        pp[l] = (fgw_params){.R = l == top ? r_top : 1, .coarse = l != top, .patch = 1, .sub = l == 0, .lambda = 0.02f, .zbias = l == top ? 0.025f : 0.005f, .gx = 0, .gy = 0};
    }
    pp[6] = (fgw_params){.R = 0, .coarse = 0, .patch = 0, .sub = 30, .lambda = 0.6f, .zbias = 1.2f, .gx = 0, .gy = 0};
    id<MTL4ComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit | MTLStageDispatch visibilityOptions:resource_vis()];
    if (synth && !timed && g_fg_heap) { [ce copyFromBuffer:g_fg_tsbuf sourceOffset:0 toBuffer:g_fg_tsbuf destinationOffset:4 size:4]; [ce writeTimestampWithGranularity:MTL4TimestampGranularityPrecise intoHeap:g_fg_heap atIndex:2 * k]; }
    for (int l = top; l >= 0; l--) {
        id<MTLTexture> ctex = (l == top || l == top - 1) ? g_fgw_mvt : g_fgw_mv[l + 1];
        fgw_disp(ce, FGW_SEARCH, g_snap[k].pyr[l], g_snap[pk].pyr[l], ctex, g_fgw_mv[l], k, l, g_fgw_lw[l], g_fgw_lh[l]);
        if (l == top && top > 0) fgw_disp(ce, FGW_MEDIAN, g_fgw_mv[l], g_fgw_mvt, nil, nil, k, -1, g_fgw_lw[l], g_fgw_lh[l]);
    }
    fgw_disp(ce, FGW_MEDIAN, g_fgw_mv[0], g_fgw_mvf, nil, nil, k, -1, g_fgw_lw[0], g_fgw_lh[0]);
    fgw_disp(ce, FGW_CONF, g_snap[k].pyr[0], g_snap[pk].pyr[0], g_fgw_mvf, g_fgw_conf, k, 6, g_fgw_lw[0], g_fgw_lh[0]);
    fgw_disp(ce, FGW_PIN, g_fgw_mvf, g_fgw_conf, g_fgw_mvp, nil, k, -1, g_fgw_lw[0], g_fgw_lh[0]);
    if (g_fi) {
        [ce barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:MTL4VisibilityOptionDevice];
        [ce endEncoding];
        id<MTL4FXFrameInterpolator> fi = g_fi;
        if (g_fi_seq + 1 != g_snap[k].seq || period != g_fi_period) g_fg_warm = 0;
        g_fi_seq = g_snap[k].seq; g_fi_period = period;
        g_fi_pin[k] = fi;
        fi.colorTexture = col; fi.prevColorTexture = prev; fi.outputTexture = gen;
        fi.depthTexture = g_fi_depth; fi.motionTexture = g_fgw_mvp;
        fi.motionVectorScaleX = (float)col.width / fi.motionTexture.width;
        fi.motionVectorScaleY = (float)col.height / fi.motionTexture.height;
        fi.deltaTime = (float)period; fi.aspectRatio = (float)col.width / col.height;
        fi.nearPlane = 0.1f; fi.farPlane = 1000.f; fi.fieldOfView = 60.f;
        fi.depthReversed = NO; fi.jitterOffsetX = 0; fi.jitterOffsetY = 0;
        fi.shouldResetHistory = !g_fg_warm;
        [fi encodeToCommandBuffer:cb];
        ce = [cb computeCommandEncoder];
        [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit | MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
    } else {
        id<MTLTexture> prev2 = prev;
        for (int i = 0; i < g_snap_n; i++) if (i != k && i != pk && g_snap[i].seq + 2 == g_snap[k].seq && g_snap[i].tex.width == col.width && g_snap[i].tex.height == col.height && g_snap[i].tex.pixelFormat == col.pixelFormat) prev2 = g_snap[i].tex;
        fgw_disp(ce, FGW_PICK, prev, col, g_fgw_mvp, g_fgw_msel, k, 6, g_fgw_msel.width, g_fgw_msel.height);
        [g_fgw_args setTexture:prev2.gpuResourceID atIndex:4];
        fgw_disp(ce, FGW_INTERP, prev, col, g_fgw_msel, gen, k, -1, col.width, col.height);
    }
    if (g_fg_heap) {
        [ce copyFromBuffer:g_fg_tsbuf sourceOffset:4 toBuffer:g_fg_tsbuf destinationOffset:0 size:4];
        [ce writeTimestampWithGranularity:MTL4TimestampGranularityPrecise intoHeap:g_fg_heap atIndex:2 * k + 1];
    }
    [ce barrierAfterStages:MTLStageDispatch | MTLStageBlit beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    [ce endEncoding];
    g_snap[k].gen_ok = ++g_fg_warm >= (g_fi ? 3 : 1);
    if (g_snap[k].gen_ok && !(++g_fg_made % 1800))
        MLOG("frame generation: %llu frames generated, history reset %llu times", (unsigned long long)g_fg_made, (unsigned long long)g_fg_resets);
}

// Synthesis entry point called by snap_take right after copying slot k.
static void fg_snap_encode(id<MTL4CommandBuffer> cb, int k, int pk, double period) {
    g_snap[k].gen_ok = 0;
    if (mc_title()) {
        int rate = mtl_link_rate();
        double tick = nvn_link_tick_period(rate, g_link_vperiod, front_screen_max_fps(), front_screen_variable_refresh());
        int synth = fg_on() && mc_fg_period(period, rate, tick);
        static int previous = -1;
        if (fg_requested() && synth != previous) {
            MLOG("MCSM: Apple interpolation cadence %s (screen %d/%d Hz, link %d Hz, hold %.6f ms)",
                 synth ? "matched" : "inactive", front_screen_max_fps(), front_screen_capable_fps(), rate, period * 1000);
            previous = synth;
        }
        if (synth || mc_temporal()) { mc_render(cb, k, pk, period, synth); mc_composite(cb, k); }
        else g_fg_warm = 0;
        return;
    }
    int gen_period = fg_on() && period > 0.025;
    int timed = gen_period && g_fg_heap != nil;
    if (!fgw_pyramid(cb, k, timed)) { g_fg_warm = 0; return; }
    if (gen_period) fgw_encode(cb, k, pk, timed, period, gen_period); else g_fg_warm = 0;
}
