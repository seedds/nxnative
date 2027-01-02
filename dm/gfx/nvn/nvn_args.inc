// Pipeline lookup, sampled/image descriptor pools, global memory map, handle tables, and argument encoding (included by nvn_mtl.m).
// ---- Parallel precompile: pipelines met for the first time used to be compiled synchronously one by one on the submit thread; 9 misses in a row in one frame = 284 ms (heavy scene on a real device).
// After satisfying the first pipeline miss in a submission, scan ahead once along the remaining commands (replaying state only, no drawing) and kick a bounded number of normal-pass pipelines to the background;
// when the submit thread reaches that draw it only waits for 'the remaining time not yet compiled'. The compiled pipelines are identical to synchronously compiled ones (same descriptor). Pipeline keys of merged passes / specialized fragments depend on the planning result at replay time, are not predicted, and are compiled synchronously as before.
static void *pso_get_(__unsafe_unretained NvProg *pr, int pm_override, uint32_t vbuf_bias);
static void pso_predict_rest(void);
// A pipeline Metal refused: when a colour the fragment shader writes has an integer attachment, its output was most likely translated as float (a game without PC reflection has no output types,
// Tears of the Kingdom's BC4 block encoder and Ultrahand mask were the first cases). A shader with the typed-output entry point (dmsh_entry.py fs_uint) takes it for such a pipeline, and the
// six profiles' hand-written rows went with it; one without (main0 of a shape fs_uint does not know) gets the facts row that declares the outputs, for the profile's
// shader_facts_manual.tsv (merged by shader_split.py), until fs_uint knows that shape
// pm_override: -1 = as pool_mark_off() says; 0 = force marks on; 1 = force marks off (a probe frame's split draw keeps the steady pipeline)
static void *pso_get_ref_pm(__unsafe_unretained NvProg *pr, int pm_override, uint32_t vbuf_bias) { AP_B; void *r = pso_get_(pr, pm_override, vbuf_bias); AP_E(2); return r; }
static void *pso_get_ref(__unsafe_unretained NvProg *pr, MTLRenderPassDescriptor *unused) { (void)unused; return pso_get_ref_pm(pr, -1, 0); }
#define pso_get(pr, unused) ((__bridge id<MTLRenderPipelineState>)pso_get_ref(pr, unused))
#define pso_get_pm(pr, pm, bias) ((__bridge id<MTLRenderPipelineState>)pso_get_ref_pm(pr, pm, bias))
// The pipelines of slice-merged passes (g_sm_plan): the draw's pipeline built with maxVertexAmplificationCount 2, keyed with AMP_MARK. Built in the background on first use; until it is
// there the draw gets nil and goes to a pass of its own (sm_plan does not merge, draw splits a merged pass), so no frame waits for the compiler. A failed build is not tried again.
// Face-split draws' pipelines (FSP_MARK, one per colour output: fsp_plan) are built and kept here the same way
enum { SM_AMP_MAX = 128 };
static struct { pso_key k; id<MTLRenderPipelineState> ps; int done; } g_sm_amp[SM_AMP_MAX]; static int g_sm_amp_n; static os_unfair_lock g_sm_amp_lock = OS_UNFAIR_LOCK_INIT;
static id<MTLRenderPipelineState> sm_amp_get(const pso_key *k, NvShader *vs, NvShader *fs) {
    __unsafe_unretained id<MTLRenderPipelineState> c = hm_get_id(&g_pso, k); if (c) return c;
    os_unfair_lock_lock(&g_sm_amp_lock); int i = 0; for (; i < g_sm_amp_n; i++) if (!memcmp(&g_sm_amp[i].k, k, sizeof *k)) break;
    if (i < g_sm_amp_n) { id ps = g_sm_amp[i].done ? g_sm_amp[i].ps : nil; os_unfair_lock_unlock(&g_sm_amp_lock); if (ps) { hm_put_id(&g_pso, k, ps); return hm_get_id(&g_pso, k); } return nil; }
    if (g_sm_amp_n >= SM_AMP_MAX) { os_unfair_lock_unlock(&g_sm_amp_lock); return nil; }
    g_sm_amp[i].k = *k; g_sm_amp[i].ps = nil; g_sm_amp[i].done = 0; g_sm_amp_n++; os_unfair_lock_unlock(&g_sm_amp_lock);
    MTLRenderPipelineDescriptor *d = pso_desc(k, vs, fs, nil, 0); uint64_t off = pso_off(k, fs, 0); sb_pair sb = sb_pair_of(k, vs, fs);
    int face = k->fsfn == FSP_MARK;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ @autoreleasepool { NSError *e = nil; id<MTLRenderPipelineState> ps = pso_build_ex_sb(d, off, sb, &e, 1, NULL);
        if (!ps) MLOG("[RED] %s: no amplified pipeline for vertex %s fragment %s: %s (%s)", face ? "face-split draw" : "slice-merged pass", vs->key, fs ? fs->key : "-", e.localizedDescription.UTF8String,
                      face ? "those draws keep a target per layer" : "those passes stay apart");
        os_unfair_lock_lock(&g_sm_amp_lock); g_sm_amp[i].ps = ps; g_sm_amp[i].done = 1; os_unfair_lock_unlock(&g_sm_amp_lock); } });
    return nil;
}
static void *pso_get_(__unsafe_unretained NvProg *pr, int pm_override, uint32_t vbuf_bias) {
    g_pso_pull = 0;   // set again only where a pulling pipeline is returned: a stale 1 made the next draw, whose pipeline came from the cache, bind the layout block instead of its streams
    __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    if (!vs) { RED_ONCE(13, "program has no vertex shader (or it is not mapped)"); return NULL; }
    pso_key k; pso_key_fill(&k, vs, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, g_pso_lmap != NULL);
    if (k.bias_clamp) fs = nil;
    pso_key_vbuf_bias(&k, vbuf_bias);
    if (pm_override >= 0) k.pool_mark_off = ((vs && vs->rf.pool) || (fs && fs->rf.pool)) && pm_override;
    if (S.rast_discard) {
        k.fsfn = DISCARD_MARK;
        void *cached = nvn_hm_get(&g_pso, &k);
        if (cached) return cached;
        if (nvn_hm_get(&g_pso_fail, &k)) return NULL;
        NSError *error = nil;
        id<MTLRenderPipelineState> ps = pso_build_ex_sb(pso_desc(&k, vs, nil, nil, 0), pso_off(&k, nil, 0), sb_pair_of(&k, vs, nil), &error, 1, NULL);
        if (ps) hm_put_id(&g_pso, &k, ps);
        else { MLOG("[RED] rasterizer-discard pipeline (vertex %s): %s", vs->key, error.localizedDescription.UTF8String); hm_put_id(&g_pso_fail, &k, NSNull.null); }
        return (__bridge void *)ps;
    }
    if (g_pso_lmap) { memcpy(k.lmap, g_pso_lmap, 8); k.fsfn = (__bridge void *)g_pso_fsfn; }
    if (g_pso_amp) { if (k.fsfn || g_pso_lmap) return NULL; k.fsfn = AMP_MARK; return (__bridge void *)sm_amp_get(&k, vs, fs); }   // a slice-merged pass's pipeline: built in the background, nil until then
    // A layout with an attribute Metal's vertex fetch cannot read draws with the pulling pipeline as its own (pull_conversion, pull_pso). DM_PSO_PULL_ALL=1 (diagnostic): every
    // draw that has a pulling pipeline ready (hybrid_get) draws with it, never with the pipeline for its layout
    { static int all = -1; if (all < 0) { const char *ev = getenv("DM_PSO_PULL_ALL"); all = ev && !strcmp(ev, "1"); if (all) MLOG("DM_PSO_PULL_ALL=1: every draw with a pulling pipeline draws with it (diagnostic)"); }
      if (!g_pso_lmap) {
          __unsafe_unretained id<MTLRenderPipelineState> h = pull_conversion(vs, &k) ? pull_pso(&k, vs, fs) : all && hybrid_on() ? hybrid_get(&k, vs, fs) : nil;
          if (h) { g_pso_pull = 1; return (__bridge void *)h; }
      } }
    void *cached = pso_gen_get(&g_pso, &g_pso_evict, &g_pso_warm, &k);
    PD("J pipeline source=draw pass=%llu key=%016llx cache=%d vs=%s fs=%s depth=%u stencil=%u samples=%u", g_pass.serial,
       (unsigned long long)nvn_hm_hash(&k, sizeof k), cached != NULL, vs->key, fs ? fs->key : "-", k.dfmt, k.sfmt, k.samples);
    if (cached) return cached;
    if (nvn_hm_get(&g_pso_fail, &k)) return NULL;
    id<MTLRenderPipelineState> ps = nil; int took = 0, fast = 0, archived = 0;
    NSError *e = nil; uint64_t bt = bp_now(), pred0 = g_pt_pred_ns;
    g_pso_pull = 0; int why = g_pso_lmap ? 1 : 0;
    if (!took && !g_pso_lmap && hybrid_on()) {
        why = !vs->has_pull || vs->layer_out || k.bias_clamp ? 3 : 4;
        int st = pso_pend_try_a(&k, &ps, &archived);
        if (st == 2) took = 1;   // built in the background (nil: it failed, and is built again below for its message)
        else {
            if (st == 0) {
                ps = pso_build_ex_sb(pso_desc(&k, vs, fs, nil, 0), pso_off(&k, fs, 0), sb_pair_of(&k, vs, fs), &e, 0, &archived);   // its base made or archived: no compile
                if (ps) fast = 1;
            }
            if (!ps) {
                // Demand first (main's order): the draw's own pipeline is queued before the prediction admits speculative builds; with a stand-in nothing waits for it
                __unsafe_unretained id<MTLRenderPipelineState> h = hybrid_get(&k, vs, fs);
                if (h) {
                    if (st == 0) pso_pend_demand(&k, vs, fs);
                    demand_record(&k, vs, fs);
                    g_pso_pull = 1; g_hy_ns += bp_now() - bt;
                    if (pso_predict_due(st == 0)) { uint64_t t0 = bp_now(); pso_predict_rest(); g_bp_pso_ns += bp_now() - t0; }
                    return (__bridge void *)h;
                }
            }
        }
    }
    if (!ps && !took) {
        ps = g_pso_lmap ? nil : pso_pend_take_a(&k, &archived);
        if (ps) g_pp_taken++;
    } else if (took && ps) g_pp_taken++;
    if (!ps) {
        MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, g_pso_fsfn, g_pso_lmap != NULL);
        ps = pso_build_ex_sb(d, pso_off(&k, fs, g_pso_lmap != NULL), sb_pair_of(&k, vs, fs), &e, 1, &archived);
    }
    if (!took && !fast) {   // the draw waited for a compile (built here, made from its queued build, or waited for its running build)
        uint64_t w = bp_now() - bt - (g_pt_pred_ns - pred0); g_pw_n[why]++; g_pw_ns[why] += w;
        static int lg = -1; if (lg < 0) { const char *ev = getenv("DM_PSO_WAITLOG"); lg = ev && !strcmp(ev, "1") ? 40 : 0; }
        if (lg > 0 && w > 20000000) { lg--; MLOG("pipeline wait %.1f ms (%s): vertex %s fragment %s, %u samples", w / 1e6, g_pw_why[why], vs->key, fs ? fs->key : "-", k.samples); }
    }
    g_bp_pso_n++; g_bp_pso_ns += bp_now() - bt;
    if (!ps) {
        if (k.icb) {
            static int icb_n;
            if (icb_n++ < 16) MLOG("ICB render pipeline unsupported (vertex %s fragment %s): %s; falling back to indirect draws", vs->key, fs ? fs->key : "-", e.localizedDescription.UTF8String);
        } else {
            char hint[200]; MLOG("[RED] failed to create render pipeline (vertex %s fragment %s): %s%s", vs->key, fs ? fs->key : "-", e.localizedDescription.UTF8String, pso_fout_hint(fs, g_pass.cfmt, hint, sizeof hint));
        }
        hm_put_id(&g_pso_fail, &k, NSNull.null); return NULL;
    }
    { pso_skey sk; char shex[sizeof sk * 2 + 1]; pso_skey_from(&k, vs, fs, g_pso_lmap != NULL, g_pso_lmap ? &g_pso_fz : NULL, &sk); pso_skey_hex(&sk, shex);
      pso_record("R\t%s\n", shex);
      pso_user_record("R\t%s\n", shex); }
    pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &k, ps, archived && !g_pso_lmap);
    // Metal may serialize requests internally. Submit the pipeline needed now before speculative work, and preserve record-on-use above.
    static int predict = -1; if (predict < 0) { const char *e = getenv("DM_NVN_PREDICT"); predict = !(e && !strcmp(e, "0")); if (!predict) MLOG("DM_NVN_PREDICT=0: no parallel precompile prediction"); }
    if (predict && pso_predict_due(1)) {
        uint64_t scan_t0 = bp_now(); pso_predict_rest();
        g_bp_pso_ns += bp_now() - scan_t0;   // Keep lookahead work in the pipeline-miss timing, as before
    }
    return (__bridge void *)ps;
}
static id<MTLDepthStencilState> dss_get(int has_depth, int has_stencil) {
    struct { ds_st ds; uint32_t vm[2], wm[2]; int hd, hs; } k;
    memset(&k, 0, sizeof k); k.ds = S.ds; memcpy(k.vm, S.st_vmask, 8); memcpy(k.wm, S.st_wmask, 8); k.hd = has_depth; k.hs = has_stencil;
    if (!g_dss.klen) g_dss.klen = sizeof k;
    id<MTLDepthStencilState> s = hm_get_id(&g_dss, &k);
    if (s) return s;
    MTLDepthStencilDescriptor *d = [MTLDepthStencilDescriptor new];
    if (has_depth && S.ds.dt) { d.depthCompareFunction = (MTLCompareFunction)(S.ds.df - 1); d.depthWriteEnabled = S.ds.dw; }
    if (has_stencil && S.ds.st) {
        MTLStencilDescriptor *f = [MTLStencilDescriptor new], *b = [MTLStencilDescriptor new];
        f.stencilCompareFunction = (MTLCompareFunction)(S.ds.sf_f - 1); f.stencilFailureOperation = (MTLStencilOperation)(S.ds.fail_f - 1);
        f.depthFailureOperation = (MTLStencilOperation)(S.ds.zfail_f - 1); f.depthStencilPassOperation = (MTLStencilOperation)(S.ds.zpass_f - 1);
        f.readMask = S.st_vmask[0]; f.writeMask = S.st_wmask[0];
        b.stencilCompareFunction = (MTLCompareFunction)(S.ds.sf_b - 1); b.stencilFailureOperation = (MTLStencilOperation)(S.ds.fail_b - 1);
        b.depthFailureOperation = (MTLStencilOperation)(S.ds.zfail_b - 1); b.depthStencilPassOperation = (MTLStencilOperation)(S.ds.zpass_b - 1);
        b.readMask = S.st_vmask[1]; b.writeMask = S.st_wmask[1];
        d.frontFaceStencil = f; d.backFaceStencil = b;
    }
    s = [g_dev newDepthStencilStateWithDescriptor:d];
    hm_put_id(&g_dss, &k, s);
    return s;
}
// Argument buffer: filled item by item per the B reflection (uniform slot r, separate texture / sampler slot r, storage buffer slot r, driver segments c0 / c2, c1, support_buffer)
// Unbound resources read 0: give all-zero dummy resources (NVN descriptors 0..255 are reserved for the driver; the game binding handle 0 means 'this slot is empty')
static uint64_t g_dummy_img_rid[DMY_NT][4], g_dummy_tbuf_rid[4];
static id<MTLTexture> dummy_tex(int dtt, int dpf) {
    static __strong id<MTLTexture> cache[DMY_NT][4];
    MTLTextureType tt = (MTLTextureType)dtt;
    MTLPixelFormat pf = dpf == NVN_DPF_DEPTH ? MTLPixelFormatDepth32Float : dpf == NVN_DPF_UINT ? MTLPixelFormatRGBA32Uint : dpf == NVN_DPF_SINT ? MTLPixelFormatRGBA32Sint : MTLPixelFormatRGBA8Unorm;
    id<MTLTexture> t = cache[dtt % DMY_NT][dpf & 3];
    if (t) return t;
    MTLTextureDescriptor *d = [MTLTextureDescriptor new];
    d.textureType = tt; d.pixelFormat = pf; d.width = d.height = d.depth = 1; d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
    if (tt == MTLTextureType2DMultisample || tt == MTLTextureType2DMultisampleArray) {
        // A multisample slot takes only a multisample texture, which lives in private storage: cleared to 0 by a render pass (128-bit integer formats have no multisample form)
        if (dpf == NVN_DPF_UINT) d.pixelFormat = MTLPixelFormatRGBA16Uint; else if (dpf == NVN_DPF_SINT) d.pixelFormat = MTLPixelFormatRGBA16Sint;
        d.sampleCount = 4; d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
        if (!(t = [g_dev newTextureWithDescriptor:d])) { RED_ONCE(139, "cannot create the zero multisample texture (type %lu, Metal format %lu)", (unsigned long)tt, (unsigned long)d.pixelFormat); return nil; }
        MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
        if (dpf == NVN_DPF_DEPTH) { rp.depthAttachment.texture = t; rp.depthAttachment.loadAction = MTLLoadActionClear; rp.depthAttachment.clearDepth = 0; rp.depthAttachment.storeAction = MTLStoreActionStore; }
        else { rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0); rp.colorAttachments[0].storeAction = MTLStoreActionStore; }
        id<MTLCommandBuffer> cb = cl_cb(); [[cb renderCommandEncoderWithDescriptor:rp] endEncoding]; [cb commit]; [cb waitUntilCompleted];
        cache[dtt % DMY_NT][dpf & 3] = t; g_dummy_tex_rid[dtt % DMY_NT][dpf & 3] = t.gpuResourceID._impl; res_add(t);
        return t;
    }
    t = [g_dev newTextureWithDescriptor:d];   // Shared storage is all zeros when newly created
    if (pf != MTLPixelFormatDepth32Float) { uint8_t z[64] = {0}; NSUInteger faces = tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray ? 6 : 1;
        for (NSUInteger f = 0; f < faces; f++) [t replaceRegion:MTLRegionMake3D(0, 0, 0, 1, 1, 1) mipmapLevel:0 slice:f withBytes:z bytesPerRow:16 bytesPerImage:16]; }
    cache[dtt % DMY_NT][dpf & 3] = t; g_dummy_tex_rid[dtt % DMY_NT][dpf & 3] = t.gpuResourceID._impl; res_add(t);
    return t;
}
// Write sink for unbound image slots: kept separate from the dummy textures that read 0 (writes must not pollute them); one is shared per same type and same pixel class
static id<MTLTexture> dummy_img(int dtt, int dpf) {
    static __strong id<MTLTexture> cache[DMY_NT][4];
    id<MTLTexture> t = cache[dtt % DMY_NT][dpf & 3]; if (t) return t;
    MTLPixelFormat pf = dpf == NVN_DPF_UINT ? MTLPixelFormatRGBA32Uint : dpf == NVN_DPF_SINT ? MTLPixelFormatRGBA32Sint : MTLPixelFormatRGBA16Float;
    if ((MTLTextureType)dtt == MTLTextureTypeTextureBuffer) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:pf width:16 resourceOptions:MTLResourceStorageModePrivate usage:MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite];
        id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModePrivate]; res_add(b);
        t = [b newTextureWithDescriptor:d offset:0 bytesPerRow:256];
    } else {
        MTLTextureDescriptor *d = [MTLTextureDescriptor new];
        d.textureType = (MTLTextureType)dtt; d.pixelFormat = pf;
        d.width = d.height = d.depth = 1; d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
        t = [g_dev newTextureWithDescriptor:d];
    }
    cache[dtt % DMY_NT][dpf & 3] = t; g_dummy_img_rid[dtt % DMY_NT][dpf & 3] = t.gpuResourceID._impl; res_add(t); return t;
}
static id<MTLBuffer> dummy_buf(void);
static id<MTLTexture> dummy_tbuf(int dpf) {   // Unbound typed buffer: all zeros (pixel class matches the shader's texture_buffer<T>)
    static __strong id<MTLTexture> cache[4];
    id<MTLTexture> t = cache[dpf & 3]; if (t) return t;
    MTLPixelFormat pf = dpf == NVN_DPF_UINT ? MTLPixelFormatRGBA32Uint : dpf == NVN_DPF_SINT ? MTLPixelFormatRGBA32Sint : MTLPixelFormatRGBA32Float;
    id<MTLBuffer> b = dummy_buf();
    MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:pf width:b.length / 16 resourceOptions:b.resourceOptions usage:MTLTextureUsageShaderRead];
    t = [b newTextureWithDescriptor:d offset:0 bytesPerRow:b.length];
    cache[dpf & 3] = t; g_dummy_tbuf_rid[dpf & 3] = t.gpuResourceID._impl; return t;
}
// A buffer texture's view (tex_mtl, target BUFFER) starts at the aligned boundary below its pool offset, wider by the elements in between: their count, which a shader with an offset table
// entry for the binding adds to its coordinates (the translator's TranslationFlags.MetalBufferImageBias), from the texture's own view and its registered width. 0 for any other texture,
// and for anything bound in its place (a dummy, a copy)
static uint32_t tbuf_lead(int tid, id<MTLTexture> t) {
    if (!t || t.textureType != MTLTextureTypeTextureBuffer || tid < 0 || tid >= g_ntreg || !g_treg[tid].ok || g_treg[tid].t.d.target != NVN_TEXTURE_TARGET_BUFFER) return 0;
    id<MTLTexture> root = t; while (root.parentTexture) root = root.parentTexture;   // a format or swizzle view keeps its parent's buffer and width
    void *ov = NULL; tex_fast_rid(tid, &ov); id<MTLTexture> own = (__bridge id<MTLTexture>)ov; while (own.parentTexture) own = own.parentTexture;   // the ID's view may be a swizzle view of it
    if (root != own && (!own || !root.buffer || root.buffer != own.buffer || root.bufferOffset != own.bufferOffset || root.width != own.width)) return 0;
    uint32_t n = g_treg[tid].t.d.width;
    return root.width > n ? (uint32_t)(root.width - n) : 0;
}
// A buffer texture whose view starts before its offset (tbuf_lead), read through a binding with no offset table entry (a shader whose buffer textures take more than the table's
// DMSH_TBIAS_SLOTS entries), is read through a copy of its own bytes at an aligned offset of a shared staging block, made at its first binding in each submission. The fallback of
// the offset table: FINAL FANTASY RESONANCE's particle vertex factories read their CPU-written particle data so (village fires, smoke and muzzle flashes drawn at the wrong scale or
// flickering) before their slot arrays had entries. The copy holds what the CPU wrote before the submission was encoded: a GPU write in the same submission, or in one still running,
// is not seen, and a pool the CPU cannot access is bound as is (reported once). Caller holds g_rmu
enum { TBS_BLOCK = 4u << 20, TBS_CACHE = 512 };
static id<MTLBuffer> g_tbs_blk; static size_t g_tbs_off; static NSMutableArray *g_tbs_views;
static struct { __unsafe_unretained id<MTLTexture> src, copy; uint64_t epoch, rid; } g_tbs_cache[TBS_CACHE];
static uint64_t g_tbs_copies;
static id<MTLTexture> tbuf_shadow(int tid, id<MTLTexture> t, uint64_t *rid) {
    uint32_t lead = tbuf_lead(tid, t);
    if (!lead) return t;
    id<MTLTexture> root = t; while (root.parentTexture) root = root.parentTexture;   // a swizzled view keeps its parent's buffer
    int bw, bh, bpb = nvn_fmt_bpb(g_treg[tid].t.d.format, &bw, &bh);
    id<MTLBuffer> src = root.buffer; NSUInteger off = root.bufferOffset + (NSUInteger)lead * (NSUInteger)bpb, w = t.width - lead;
    if (!src || bpb <= 0 || off >= src.length) return t;
    // Preserve the unsupported-storage fallback without making an invalid CPU-access query.
    if (src.storageMode == MTLStorageModePrivate || !src.contents) { RED_ONCE(117, "buffer texture at pool offset %#lx (below Metal's view alignment) in a pool the CPU cannot access, read through a binding with no offset table entry: read %u elements early", (unsigned long)off, lead); return t; }
    unsigned k = (unsigned)(((uintptr_t)(__bridge void *)t >> 4) % TBS_CACHE);
    if (g_tbs_cache[k].src == t && g_tbs_cache[k].epoch == g_fence + 1) { *rid = g_tbs_cache[k].rid; return g_tbs_cache[k].copy; }
    size_t bytes = (size_t)w * (size_t)bpb, row = (bytes + 255u) & ~(size_t)255u, n = bytes < src.length - off ? bytes : src.length - off;   // 256: a multiple of every view alignment
    if (!g_tbs_blk || g_tbs_off + row > g_tbs_blk.length) {   // a full block and its views are released once the submissions that read them are done
        if (g_tbs_blk) { defer_obj_release(g_tbs_blk); defer_obj_release(g_tbs_views); }
        g_tbs_blk = [g_dev newBufferWithLength:row > TBS_BLOCK ? row : TBS_BLOCK options:MTLResourceStorageModeShared | MTLResourceCPUCacheModeWriteCombined];
        if (!g_tbs_blk) { RED_ONCE(118, "no staging block for buffer textures below Metal's view alignment"); return t; }
        res_add(g_tbs_blk); g_tbs_views = [NSMutableArray array]; g_tbs_off = 0;
    }
    memcpy((uint8_t *)g_tbs_blk.contents + g_tbs_off, (const uint8_t *)src.contents + off, n);
    MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:t.pixelFormat width:w resourceOptions:g_tbs_blk.resourceOptions usage:MTLTextureUsageShaderRead];
    d.swizzle = t.swizzle;
    id<MTLTexture> c = [g_tbs_blk newTextureWithDescriptor:d offset:g_tbs_off bytesPerRow:row];
    if (!c) { RED_ONCE(118, "cannot copy a buffer texture below Metal's view alignment (%lu elements, format %lu)", (unsigned long)w, (unsigned long)t.pixelFormat); return t; }
    g_tbs_off += row; [g_tbs_views addObject:c];
    if (!g_tbs_copies++) MLOG("buffer texture at pool offset %#lx (below Metal's view alignment) read through an aligned copy, its binding having no offset table entry: %lu elements, format %lu, %zu bytes (first case)", (unsigned long)off, (unsigned long)w, (unsigned long)t.pixelFormat, n);
    g_tbs_cache[k].src = t; g_tbs_cache[k].copy = c; g_tbs_cache[k].epoch = g_fence + 1; g_tbs_cache[k].rid = *rid = c.gpuResourceID._impl;
    return c;
}
static id<MTLSamplerState> dummy_samp(void) {
    static id<MTLSamplerState> s; if (!s) { MTLSamplerDescriptor *d = [MTLSamplerDescriptor new]; d.supportArgumentBuffers = YES; s = [g_dev newSamplerStateWithDescriptor:d]; }
    return s;
}
static uint64_t dummy_samp_rid(void) { static uint64_t rid; if (!rid) rid = dummy_samp().gpuResourceID._impl; return rid; }
// The pools a handle traced to no slot reads (nvn_refl.h TEXP / SAMPP, dmsh_reflect.py pool_arrays): Mario Party Superstars' characters take their light textures' handles from a storage
// buffer. One buffer per element type and pool base: the bound n (DMSH_POOL_HEAD bytes), then the resource ID of each ID of the pool bound at the draw (base = S.tex_base / S.samp_base,
// as ubo_tex_id adds), the dummy where an ID holds nothing or a texture of another type, and the dummy at n for IDs past the table. Patched or rebuilt when a registration or a texture's
// storage changes (g_reg_gen, g_ser_gen); the old buffer goes when the submissions that used it have completed. Every texture is in the residency set already (res_add at creation). Caller holds g_rmu
#define POOL_SNAPS 24
#define POOL_LOG_SLOTS (POOL_SNAPS + 16)   // POOL_SNAPS sampled pools + IMG_POOLS image pools
// Each table keeps two lists of IDs, so that a change takes again only the IDs it can reach (n -1: more than POOL_IDS_MAX of them, and that change builds the table whole):
// dead: the IDs a texture table holds the dummy for because their storage did not exist (pool_entry), which a memory pool added later can bring (REG_POOL);
// trans: the IDs whose entry is a view of a retired registration made in submission sub, which goes at that submission's end (treg_finish_submission), so the next submission
// takes them again. Walking through Ocarina of Time's Kokiri Forest, about 100 of its 33,025 IDs hold such a view; more than 1,024 while it streams an area in behind its pause menu.
// A list holds as many IDs as one patch takes (pool_gpu): with 1,024 as its limit, each submission behind that menu built the table whole (1,927 of about 2,000 builds,
// 1.4-1.6 a frame of 9 ms, 50-55 fps for five seconds; PR #2389)
enum { POOL_IDS_MAX = 32768 };   // the IDs a patch takes at most, and a list holds
typedef struct { int *v, n, cap; } pool_ids;
typedef struct { __strong id<MTLBuffer> buf; uint64_t gpu, reg, ser, ser_live, frame, sub, trans_gen, sync_sub; int samp, dtt, dpf, base, left, left_req; pool_ids dead, trans; int over; uint8_t handed_out; } pool_snap;   // sync_sub: last submission in which this table was validated; trans_gen: g_treg_trans_gen when owner-held retired views were taken; over: its last walk found the budget full, so what it left out has its stand-in (pool_stand); handed_out: 1 once returned to an argument buffer (0 = fresh fork, safe to patch in place)
static pool_snap g_psnap[POOL_SNAPS]; static unsigned g_psnap_next;
// Each table's log of the entries written into it since its build: the patches' (pool_walk) and the scan updates' (pool_seen_scan, pool_stand_scan), so a spare the table left at log
// position lpos is brought up to date by the entries after it (pool_patch_take). A ring of a quarter of the table's entries: past that a whole copy is cheaper than the writes. build: the
// table's build (g_pool_build), which a spare names, so a spare of an earlier build, or of another table in that slot, is never brought up to date from this log
static struct { uint32_t *at; uint64_t *v; uint32_t *lead; uint64_t n, build; uint32_t cap; } g_plog[POOL_LOG_SLOTS]; static uint64_t g_pool_build;
static inline void plog_add_lead_k(int k, uint32_t at, uint64_t v, uint32_t lead) {
    if ((unsigned)k >= POOL_LOG_SLOTS || !g_plog[k].cap) return;
    uint32_t j = (uint32_t)(g_plog[k].n++ % g_plog[k].cap); g_plog[k].at[j] = at; g_plog[k].v[j] = v;
    if (g_plog[k].lead) g_plog[k].lead[j] = lead;
}
static inline void plog_add_lead(const pool_snap *q, uint32_t at, uint64_t v, uint32_t lead) {
    plog_add_lead_k((int)(q - g_psnap), at, v, lead);
}
static inline void plog_add(const pool_snap *q, uint32_t at, uint64_t v) { plog_add_lead(q, at, v, 0xffffffffu); }
static void plog_build_k(int k, int n, int is_tbuf) {   // table slot k built anew with n IDs: its log starts over
    uint32_t cap = MAX(64u, (uint32_t)(n + 1) / 4);
    int resized = cap != g_plog[k].cap;
    if (resized) { g_plog[k].at = realloc_or_die(g_plog[k].at, cap * sizeof *g_plog[k].at, "a pool table's log"); g_plog[k].v = realloc_or_die(g_plog[k].v, cap * sizeof *g_plog[k].v, "a pool table's log"); g_plog[k].cap = cap; }
    if (is_tbuf && (resized || !g_plog[k].lead)) g_plog[k].lead = realloc_or_die(g_plog[k].lead, cap * sizeof *g_plog[k].lead, "a texture-buffer pool table's log");
    else if (!is_tbuf && g_plog[k].lead) { free(g_plog[k].lead); g_plog[k].lead = NULL; }
    g_plog[k].n = 0; g_plog[k].build = ++g_pool_build;
}
static void plog_build(const pool_snap *q, int n, int is_tbuf) { plog_build_k((int)(q - g_psnap), n, is_tbuf); }
static uint64_t g_psnap_gen = 1;   // bumped by each sampled or image pool rebuild/patch: an argument block holding a pool address is not reused past it (encode_args_)
static uint64_t g_tex_snap_gen = 1;   // bumped only by sampled pool (g_psnap) rebuild/patch: fb_pool_depth checks this so image pool patches do not force redundant table copies
static uint64_t g_stat_pool_builds; static double g_stat_pool_ms;
static uint64_t g_stat_pool_why[5];   // why a table was built whole: no table of its kind, a registration changed (g_reg_gen), a texture's storage changed (g_ser_gen), retired IDs of an earlier submission, textures left out (the walk goes on)
// Tables patched or kept on noted changes alone; why not: [0] too many changes or a sparse texture, [1] a memory pool change over more than POOL_IDS_MAX IDs without storage,
// [2] resized, [3] a change without a note, [4] a new submission over more than POOL_IDS_MAX retired IDs, [5] patch buffer allocation failed. pchg / schg: of those patched or kept,
// the ones over memory pool changes and over a new submission
static uint64_t g_stat_pool_patched, g_stat_pool_kept, g_stat_pool_nopatch[6], g_stat_pool_pchg, g_stat_pool_schg;
static void ids_push(pool_ids *l, int id_) {   // past POOL_IDS_MAX the list is dropped (n -1)
    if (l->n < 0) return;
    if (l->n == POOL_IDS_MAX) { free(l->v); *l = (pool_ids){NULL, -1, 0}; return; }
    if (l->n == l->cap) { l->cap = l->cap ? l->cap * 2 : 16; l->v = realloc_or_die(l->v, (size_t)l->cap * sizeof *l->v, "the pool tables' ID lists"); }
    l->v[l->n++] = id_;
}
// A list being made: each ID once (a stamp per ID, one stamp table per kind of list: [0] dead, [1] trans, [2] pkg, [3] spkg, [4] spkg_fb, [5] patch ids dedup)
static struct { uint32_t *stamp; int cap; uint32_t cur; } g_pids[6];
static void ids_begin(int k) { if (!++g_pids[k].cur) { if (g_pids[k].stamp) memset(g_pids[k].stamp, 0, (size_t)g_pids[k].cap * sizeof *g_pids[k].stamp); g_pids[k].cur = 1; } }
static void ids_mark(int k, int id_) {
    if (id_ < 0) return;
    if (id_ >= g_pids[k].cap) { int c = id_ + 4096; g_pids[k].stamp = realloc_or_die(g_pids[k].stamp, (size_t)c * sizeof *g_pids[k].stamp, "the pool tables' ID lists");
        memset(g_pids[k].stamp + g_pids[k].cap, 0, (size_t)(c - g_pids[k].cap) * sizeof *g_pids[k].stamp); g_pids[k].cap = c; }
    g_pids[k].stamp[id_] = g_pids[k].cur;
}
static void ids_add(int k, pool_ids *l, int id_) {
    if (l->n < 0 || id_ < 0) return;
    if (id_ >= g_pids[k].cap) { int c = id_ + 4096; g_pids[k].stamp = realloc_or_die(g_pids[k].stamp, (size_t)c * sizeof *g_pids[k].stamp, "the pool tables' ID lists");
        memset(g_pids[k].stamp + g_pids[k].cap, 0, (size_t)(c - g_pids[k].cap) * sizeof *g_pids[k].stamp); g_pids[k].cap = c; }
    if (g_pids[k].stamp[id_] == g_pids[k].cur) return;
    g_pids[k].stamp[id_] = g_pids[k].cur;
    ids_push(l, id_);
}
static void ids_keep(int k, pool_ids *l, const pool_ids *old) {   // an earlier list carried over
    if (old->n < 0) { free(l->v); *l = (pool_ids){NULL, -1, 0}; return; }
    for (int i = 0; i < old->n; i++) ids_add(k, l, old->v[i]);
}
// Whether a registered texture's storage still exists, before pool_gpu makes a texture no draw has bound: a game leaves IDs registered after it is done with their textures, and the
// first pool walk in Mario Party Superstars crashed once in nvn_sparse_protect (pkg_upload ← tex_by_id ← pool_gpu) on a garbage pool->vp, which ID it was was not caught, as FINAL
// FANTASY RESONANCE did later (GitHub issue #934; treg_gone, tex_mtl_ now stop that on every route). So: its memory pool object is live (nvnMemoryPoolFinalize clears the magic; freed
// and reused memory does not hold it) and an ordinary pool's storage lies in a pool the host maps (mtl_addr; otherwise the upload would read the guest address on the CPU)
static int tex_storage_live(const tex_t *t) {
    const pool_t *p = t->pool;
    if (p && p->magic != MAGIC('P', 'O', 'O', 'L')) return 0;
    if (p && nvn_sparse_pool(p)) return 1;
    return mtl_addr_known((uint64_t)(uintptr_t)t->mem, t->L.size ? t->L.size : 1);
}
// A handle read from game memory may name any registered texture, and on the console that costs nothing: the data is in the pool, and a handle is a number. Here each is a Metal texture beside the
// pool's copy, and making them all took Ocarina of Time's Kokiri Forest past Metal's 12.1 GB working set on a 16 GB Mac, once into a kernel panic in IOGPUGroupMemory at 14.7 GB wired. Shaders read few of
// them: about 300 of its 33,000 IDs, about 1 GB. So a shader's read sets the ID's bit (pool_seen, dmsh_reflect.py pool_arrays) and those are made whatever the budget, up to POOL_REQ_BYTES a frame, which
// was also the black scenery: a budget without this left out exactly the large textures those shaders read. A walk still makes the smallest textures up front, POOL_FRAME_BYTES a frame up to a twentieth of
// the working set, as a pass that runs once (a bake) has no second frame to find its texture in. Each upload reads pages the system may have swapped out and wires them: one 300-frame window spent 8.6 s
// in residency commits. A read of the rest finds the dummy for a few frames
enum { POOL_FRAME_BYTES = 32u << 20, POOL_REQ_BYTES = 128u << 20, POOL_SUB_MS = 2 };
static uint64_t g_walk_frame = ~0ull, g_walk_spent, g_walk_sub = ~0ull; static double g_walk_ms; static int g_walk_over;
static uint64_t pool_tex_size(const tex_t *t) { return t->L.size ? t->L.size : 1; }
static int pool_size_cmp(const void *a, const void *b) { uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b; return x < y ? -1 : x > y; }
static uint64_t pool_budget(void) { return g_dev.recommendedMaxWorkingSetSize / 20; }
static uint64_t g_walk_req;
// A render target no pass has written holds nothing to read, and a pass makes its texture when it renders. Made for a read, one that only registers next frame's target took three times the
// textures and 17 GB allocated on Ocarina of Time: the game re-registers its IDs with transient targets, whose IDs a shader read as the previous texture
static int alias_shared(const tex_t *t) {
    if (!t || !t->pool) return 0;
    alias_key ak = tex_alias_key(t);
    return own_alias_has_any(&ak, srgb_twins(ak.d.format));
}
static int tex_already_made(const tex_t *t) { return own_peek_ref(t->serial) != NULL || pkg_shared(t) != nil || alias_shared(t); }
static int pool_unwritten_target(const tex_t *t) { return (t->d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) && t->serial && !tex_already_made(t) && !tex_from_storage(t); }
static int pool_budget_full(void) { return g_dev.currentAllocatedSize >= pool_budget(); }
static uint64_t pool_room(void) {   // what this frame may still make: its share of POOL_FRAME_BYTES, within the budget
    uint64_t f = atomic_load(&g_cur_frame); if (f != g_walk_frame) { g_walk_frame = f; g_walk_spent = 0; g_walk_req = 0; }
    uint64_t want = pool_budget(), have = g_dev.currentAllocatedSize, room = have < want ? want - have : 0;
    g_walk_over = have >= want;
    uint64_t left = g_walk_spent < POOL_FRAME_BYTES ? POOL_FRAME_BYTES - g_walk_spent : 0; if (room > left) room = left;
    return room;
}
static uint64_t pool_walk_limit(int base, int n) {   // the largest texture this walk may make: this frame's room, spent from the smallest up. UINT64_MAX while they all fit
    uint64_t room = pool_room(), sum = 0;
    if (!room) return 0;   // no need to size a walk that can make nothing (33,024 IDs, a table lookup each)
    uint64_t *z = malloc(sizeof *z * (size_t)n); int m = 0;
    if (!z) return UINT64_MAX;
    for (int i = 0; i < n; i++) { int id_ = base + i; if (id_ >= 0 && id_ < g_ntreg && g_treg[id_].ok && !g_treg[id_].gone && !g_treg[id_].view && !tex_already_made(&g_treg[id_].t)) { z[m] = pool_tex_size(&g_treg[id_].t); sum += z[m]; m++; } }
    uint64_t limit = UINT64_MAX;
    if (sum > room) {
        qsort(z, (size_t)m, sizeof *z, pool_size_cmp);
        limit = 0; sum = 0;
        for (int i = 0; i < m && sum + z[i] <= room; i++) { sum += z[i]; limit = z[i]; }
    }
    free(z);
    return limit;
}
static uint64_t pool_seen_gpu(void) {
    if (!g_seen_buf) { g_seen_buf = [g_dev newBufferWithLength:POOL_SEEN_TYPES * POOL_SEEN_WORDS * 4 options:MTLResourceStorageModeShared]; if (g_seen_buf) { res_add(g_seen_buf); res_commit(); } }
    return g_seen_buf ? g_seen_buf.gpuAddress : 0;
}
static uint64_t pool_seen_gpu_t(int dtt) { uint64_t base = pool_seen_gpu(); return base ? base + (uint64_t)(dtt >= 0 && dtt < POOL_SEEN_TYPES ? seen_sec(dtt) : 0) * POOL_SEEN_WORDS * 4 : 0; }   // the section of a table of type dtt
// Newly read IDs also update the existing tables via copy-on-write (pool_snap_set), never mutating a buffer an in-flight submission may read (a newly made texture is not in the residency set
// until this submission commits). At most POOL_REQ_BYTES of new textures a frame; the rest wait in g_seen_todo. Caller holds g_rmu
static uint64_t g_fb_split_pool; static int g_fb_dread_pool;   // the passes ended because a pool shader that may read the depth attachment came before a depth write: if a later area reads its main depth through a pool, this counts what that costs
// The depth and stencil textures shaders have read through a pool, from the bitmap at each submission, by what makes them one Metal texture (alias_key): a pool shader may name any registered texture, and a game can keep its depth attachment in the very pool the draw reads,
// so what the pool could hold says nothing; fb_prepare asks this whether a draw can have read the depth attachment it would otherwise have to end the pass for
typedef struct { uint64_t pool; int64_t off; } pool_ds_loc;
static nvn_hmap g_pool_ds = {.klen = sizeof(alias_key)};
static nvn_hmap g_pool_ds_loc = {.klen = sizeof(pool_ds_loc)};
static uint64_t g_pool_ds_gen;
static void pool_ds_note(int id_) {
    if (id_ < 0 || id_ >= g_ntreg || !g_treg[id_].ok || !fmt_depth(g_treg[id_].t.d.format)) return;
    alias_key k = tex_alias_key(&g_treg[id_].t);
    pool_ds_loc loc = {k.pool, k.off};
    int chg = 0;
    if (!nvn_hm_get(&g_pool_ds, &k)) { nvn_hm_put(&g_pool_ds, &k, (void *)1); chg = 1; }
    if (loc.pool && !nvn_hm_get(&g_pool_ds_loc, &loc)) { nvn_hm_put(&g_pool_ds_loc, &loc, (void *)1); chg = 1; }
    if (chg) g_pool_ds_gen++;
}
static int pool_ds_read(const tex_t *t) {
    static uint64_t ser = 0, gen = ~0ull; static int read;   // asked for every pool draw of a pass: the answer holds until the target or the set changes
    if (t->serial != ser || g_pool_ds_gen != gen) {
        alias_key k = tex_alias_key(t);
        pool_ds_loc loc = {k.pool, k.off};
        read = nvn_hm_get(&g_pool_ds, &k) != NULL || (loc.pool && nvn_hm_get(&g_pool_ds_loc, &loc) != NULL);
        ser = t->serial; gen = g_pool_ds_gen;
    }
    return read;
}
// A stand-in for a texture the walk leaves out. Once the budget is full (pool_budget) a texture no shader has read is not made until one reads its ID, and until then its table entry
// was the dummy: the first frame that sampled it read 0, the read set the ID's bit, and the texture was there for the next frame. Ocarina of Time keeps a texture set for each piece
// of distant scenery and resolution (one level each: a BC5 texture, and two three-layer arrays, BC6H and BC7, of half its size) and registers a new set 12 to 969 frames before the
// material names it, so each such step drew its surface dark for one frame: the cliff beside the castle town wall (issue #1969). Which registrations will be read is not known
// ahead: in 58 s of play the game registered 14,455 textures that stayed unread, 9.8 GB, against 10 first reads. So the entry holds a small picture of the texture instead: its own
// levels from the first of at most STAND_LEVEL bytes on, or, when it has no level that small, its last level cut down to at most STAND_PICK bytes a layer, every n-th block of every
// n-th block row (nvn_deswizzle_pick: the blocks stay as they are, so any format Metal has goes). It is read from the storage on the CPU into a shared texture cut from a heap that
// is resident from the start: no upload batch and no residency commit, and a table may name it at once. The first read then samples the texture's own colours, coarse, for the one
// frame before the texture is there. 2D textures and 2D arrays get one, of the type, layers, format and swizzle of the view tex_by_id makes for the ID; other types, sparse pools'
// textures and depth formats hold the dummy as before. Only once the budget is full: below it a later walk makes the texture (and a table walked then is walked once more when the
// budget has filled, pool_snap.over). Made where the walk leaves the ID out, at most STAND_FRAME a frame, as an area load registers thousands at once (Ocarina of Time's Hyrule
// Field: 5,152, 82 ms in one frame without the limit); the rest wait in g_stand_todo and update the tables via copy-on-write (pool_stand_scan), as a newly read ID's texture does. In play
// the game registers about 7 a frame, 6 us each on an M4 Pro, and about 6,000 are held at a time, in 16 MB of heaps. DM_NVN_POOL_STANDIN=0: the dummy, as before
enum { STAND_LEVEL = 1024, STAND_PICK = 4096, STAND_LAYERS = 8, STAND_HEAP = 4u << 20, STAND_HEAPS = 32, STAND_FRAME = 512 };
static __strong id<MTLHeap> g_stand_heap[STAND_HEAPS]; static int g_nstand_heap, g_stand_heap_at;
static uint32_t g_stand_todo[POOL_SEEN_WORDS]; static unsigned g_stand_todo_n, g_stand_frame_n; static uint64_t g_stand_frame = ~0ull;
static uint64_t g_stand_frame_ns;
static uint64_t g_stand_budget_ns = 4000000ull;   // 4 ms per frame: bounds submit-thread stand-in work when swapped guest pages slow deswizzling
static inline void stand_frame_sync(void) {
    uint64_t f = atomic_load(&g_cur_frame);
    if (f != g_stand_frame) { g_stand_frame = f; g_stand_frame_n = 0; g_stand_frame_ns = 0; }
}
static inline int stand_budget_ok(void) {
    return g_stand_frame_n < STAND_FRAME && (!g_stand_budget_ns || g_stand_frame_ns < g_stand_budget_ns);
}
static uint64_t g_stand_made, g_stand_picked, g_stand_full, g_stand_ns, g_first_stand, g_first_dummy, g_first_dummy_big, g_first_stale;   // first reads of a texture not made: those that found a stand-in, the dummy (and of 256 KB or more), a stand-in whose levels the game has written since
static int stand_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_POOL_STANDIN"); v = !(e && !strcmp(e, "0")); } return v; }
static id<MTLTexture> stand_alloc(MTLTextureDescriptor *d) {
    for (int k = 0; k < g_nstand_heap; k++) {   // the heap that last had room first
        id<MTLTexture> t = [g_stand_heap[(g_stand_heap_at + k) % g_nstand_heap] newTextureWithDescriptor:d];
        if (t) { g_stand_heap_at = (g_stand_heap_at + k) % g_nstand_heap; return t; }
    }
    if (g_nstand_heap == STAND_HEAPS) { g_stand_full++; return nil; }
    MTLHeapDescriptor *hd = [MTLHeapDescriptor new]; hd.type = MTLHeapTypeAutomatic; hd.size = STAND_HEAP; hd.storageMode = MTLStorageModeShared;
    id<MTLHeap> h = [g_dev newHeapWithDescriptor:hd];
    if (!h) { g_stand_full++; return nil; }
    res_add(h); res_commit();   // before any table names a texture in it
    g_stand_heap_at = g_nstand_heap; g_stand_heap[g_nstand_heap++] = h;
    return [h newTextureWithDescriptor:d];
}
// What a stand-in holds of a texture: its levels from l0 on as they are (n of them, the first of w x h texels), or, when it has no level of STAND_LEVEL bytes or less, its last level
// cut down to nx x ny blocks, every step-th block of every step-th block row (nvn_deswizzle_pick). 0: none (a format without a block size, more levels than its size holds)
typedef struct { unsigned l0, n; uint32_t w, h, step, nx, ny; } stand_shape;
static int stand_shape_of(const tex_t *t, stand_shape *s) {
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    uint32_t W = MAX(t->d.width, 1u), H = MAX(t->d.height, 1u), levels = MAX(t->d.levels, 1u), fit = 1;
    while (MAX(W, H) >> fit) fit++;
    if (!bpb || levels > fit) return 0;
    memset(s, 0, sizeof *s);
    unsigned l = 0; uint32_t bx = 0, by = 0;
    for (; l < levels; l++) { bx = (MAX(W >> l, 1u) + bw - 1) / bw; by = (MAX(H >> l, 1u) + bh - 1) / bh; if ((size_t)bx * by * bpb <= STAND_LEVEL) break; }
    if (l < levels) { s->l0 = l; s->n = levels - l; s->w = MAX(W >> l, 1u); s->h = MAX(H >> l, 1u); return 1; }
    if (bpb > 16 || (bpb & (bpb - 1))) return 0;   // (a block in one 16-byte piece of the storage, nvn_deswizzle_pick)
    uint32_t step = (uint32_t)sqrt((double)bx * by * bpb / STAND_PICK); if (step < 2) step = 2;
    while ((size_t)MAX(bx / step, 1u) * MAX(by / step, 1u) * bpb > STAND_PICK) step++;
    s->l0 = levels - 1; s->n = 1; s->step = step; s->nx = MAX(bx / step, 1u); s->ny = MAX(by / step, 1u); s->w = s->nx * bw; s->h = s->ny * bh;
    return 1;
}
// The layers an ID's stand-in holds and its texture type, which are those of the view tex_by_id makes for it: a 2D texture or a 2D array, read as either. 0: another type, or layers the texture lacks
static int stand_layers(const treg_t *r, unsigned *s0, unsigned *ns, MTLTextureType *tt) {
    const tex_t *t = &r->t; int arr = t->d.target == NVN_TEXTURE_TARGET_2D_ARRAY;
    if (!arr && t->d.target != NVN_TEXTURE_TARGET_2D && t->d.target != NVN_TEXTURE_TARGET_RECTANGLE) return 0;
    unsigned depth = arr ? MAX(t->d.depth, 1u) : 1;
    *s0 = r->has_v && r->v.set_layers ? r->v.min_layer : 0; if (*s0 >= depth) return 0;
    *ns = r->has_v && r->v.set_layers && r->v.nlayers ? r->v.nlayers : depth - *s0;
    MTLTextureType base = arr ? MTLTextureType2DArray : MTLTextureType2D; *tt = r->has_v && r->v.set_target ? ttype(r->v.target, base) : base;
    if (*tt == MTLTextureType2D) *ns = 1; else if (*tt != MTLTextureType2DArray) return 0;
    return *s0 + *ns <= depth && *ns <= STAND_LAYERS;
}
// A texture in a sparse pool gets a stand-in too, from the levels it reads when every page behind them is mapped. Such a pool's storage is read through its page table (nvn_sparse_copy:
// an unmapped page of its address range stops the host with SIGBUS), each layer's bytes from the stand-in's first level to the layer's end (at most STAND_SPARSE_GATHER). PRAGMATA puts its
// streamed textures in sparse pools and maps their small levels first: left out by the walk (12 GB allocated against a budget of 0.9 GB), the materials first read at the tower-to-tablet
// cut read the dummy, and the G-buffer's base colour was 0.068 on that frame against 0.18 on the next
enum { STAND_SPARSE_GATHER = 256u << 10 };
static uint64_t g_stand_sparse, g_stand_sparse_unmapped;
// The bytes of layer y of t from level l0 to the layer's end: [*lo, *hi) of its storage. 0 when that is empty or more than STAND_SPARSE_GATHER
static int stand_span(const tex_t *t, unsigned y, unsigned l0, uint64_t *lo, uint64_t *hi) {
    *lo = (uint64_t)y * t->L.layer_size + nvn_tex_level_offset(&t->d, l0); *hi = MIN((uint64_t)(y + 1) * t->L.layer_size, t->L.size);
    return *hi > *lo && *hi - *lo <= STAND_SPARSE_GATHER;
}
// The stand-in's bytes, read from the texture's storage: into the stand-in, and their hash when asked for (pool_first_read). 0 when the storage cannot be read so
static int stand_fill(const tex_t *t, const stand_shape *s, unsigned s0, unsigned ns, id<MTLTexture> into, uint64_t *sum) {
    static uint8_t buf[STAND_PICK], *gat; int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh); uint64_t h = 1469598103934665603ull;
    int sp = t->pool && nvn_sparse_pool(t->pool);
    for (unsigned y = 0; y < ns; y++) {
        const uint8_t *src = t->mem; uint64_t at = 0, lo, hi;
        if (sp) {   // this layer's bytes from the stand-in's first level on, gathered through the page table; any page unmapped: no stand-in
            if (!stand_span(t, s0 + y, s->l0, &lo, &hi)) return 0;
            if (!gat && !(gat = malloc(STAND_SPARSE_GATHER))) return 0;
            if (nvn_sparse_copy(t->pool, gat, (uint64_t)(uintptr_t)t->mem + lo, hi - lo)) { g_stand_sparse_unmapped++; return 0; }
            src = gat; at = lo;
        }
        for (unsigned k = 0; k < s->n; k++) {
            uint32_t w = s->step ? s->w : MAX(s->w >> k, 1u), hh = s->step ? s->h : MAX(s->h >> k, 1u); size_t pitch = (size_t)((w + bw - 1) / bw) * bpb, rows = (hh + bh - 1) / bh;
            if (pitch * rows > sizeof buf) return 0;
            // a gathered layer starts at byte at of the storage: nvn_deswizzle_pick adds the level's whole-storage offset, so it is handed the storage's would-be start
            if (s->step ? nvn_deswizzle_pick(&t->d, s->l0, s0 + y, (const void *)((uintptr_t)src - at), s->step, buf, s->nx, s->ny)
                        : sp ? nvn_deswizzle_from(&t->d, s->l0 + k, s0 + y, src, at, buf, pitch) : nvn_deswizzle(&t->d, s->l0 + k, s0 + y, src, buf, pitch)) return 0;
            if (into) [into replaceRegion:MTLRegionMake2D(0, 0, w, hh) mipmapLevel:k slice:y withBytes:buf bytesPerRow:pitch bytesPerImage:pitch * rows];
            if (sum) for (size_t i = 0; i < pitch * rows; i++) h = (h ^ buf[i]) * 1099511628211ull;
        }
    }
    if (sum) *sum = h;
    return 1;
}
static int pool_first_log(void) { static int v = -1; if (v < 0) v = getenv("DM_NVN_POOL_FIRST") != NULL; return v; }
static int stand_make_(int id_);
static int stand_make(int id_) {   // Caller holds g_rmu
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW); int made = stand_make_(id_);
    uint64_t dt = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0;
    g_stand_ns += dt; g_stand_frame_ns += dt;
    return made;
}
static int stand_make_(int id_) {
    treg_t *r = &g_treg[id_]; const tex_t *t = &r->t;
    r->stand_no = STAND_NO;   // looked at: not again while this registration stands
    if (!t->mem || t->d.samples > 1 || t->d.width > 16384 || t->d.height > 16384 || fmt_depth(t->d.format) || rb_packed_shift(t->d.format) || rgb3_comp_bytes(t->d.format)
        || (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET))) return 0;
    int sp = t->pool && nvn_sparse_pool(t->pool);   // a sparse pool's: read through its page table (stand_fill)
    if ((t->d.flags & NVN_TEXTURE_FLAGS_SPARSE) && !sp) return 0;
    unsigned s0, ns; MTLTextureType tt; stand_shape sh;
    if (!stand_layers(r, &s0, &ns, &tt) || !stand_shape_of(t, &sh)) return 0;
    if (t->d.flags & NVN_TEXTURE_FLAGS_SPARSE) { uint32_t tw, th, td; int nt = nvn_tex_sparse_tiles(&t->d, &tw, &th, &td); if (nt < 0 || sh.l0 < (unsigned)nt) return 0; }   // a sparse texture's levels from its mip tail on (laid out as any texture's, sparse_make), not its tiled ones
    // A sparse pool's: every page behind the layers' levels mapped, checked before a texture is cut from the heap. A page not mapped yet (the game maps a streamed texture's small
    // levels after registering it: PRAGMATA's tablet materials, an ID registered 1,542 frames before the cut, held the dummy at the cut while its twins held their stand-ins) waits for
    // a mapping over its pages, the only thing that can map it: treg_sparse_notes lets it be looked at again, so walks and table patches do not look at it in between
    if (sp) for (unsigned y = 0; y < ns; y++) { uint64_t lo, hi;
        if (!stand_span(t, s0 + y, sh.l0, &lo, &hi)) return 0;
        if (!nvn_sparse_mapped(t->pool, (uint64_t)(uintptr_t)t->mem + lo, hi - lo)) { g_stand_sparse_unmapped++; r->stand_no = STAND_WAIT; return 0; } }
    uint32_t pf = 0, view_pf = 0; uint8_t sw[4];
    if (!nvn_fmt_to_mtl(t->d.format, &pf, NULL) || !pf) return 0;
    int need_sw = treg_swizzle(r, (MTLPixelFormat)pf, 0, sw, &view_pf);
    if (view_pf && view_pf != pf) { if (tex_need_pfv((MTLPixelFormat)pf, (MTLPixelFormat)view_pf)) return 0; pf = view_pf; }   // the sRGB or linear twin holds the same bytes; another format is a view the stand-in does not make
    MTLTextureDescriptor *d = [MTLTextureDescriptor new];
    d.textureType = tt; d.pixelFormat = (MTLPixelFormat)pf; d.width = sh.w; d.height = sh.h; d.mipmapLevelCount = sh.n; if (tt == MTLTextureType2DArray) d.arrayLength = ns;
    d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
    if (need_sw) d.swizzle = MTLTextureSwizzleChannelsMake(sw[0], sw[1], sw[2], sw[3]);
    id<MTLTexture> mt = stand_alloc(d);
    uint64_t um0 = g_stand_sparse_unmapped;
    if (!mt || !stand_fill(t, &sh, s0, ns, mt, pool_first_log() ? &r->stand_sum : NULL)) {   // the texture cut from the heap goes with mt
        if (g_stand_sparse_unmapped != um0) r->stand_no = STAND_WAIT;   // a page unmapped since the check above: that unmapping is a mapping note, and so is the one that maps it again
        return 0;
    }
    r->stand = (void *)CFBridgingRetain(mt); r->stand_rid = mt.gpuResourceID._impl; r->stand_tt1 = (uint8_t)tt + 1;
    g_stand_made++; g_stand_live++; g_stand_picked += sh.step != 0; g_stand_sparse += sp;
    return 1;
}
// What a table of type dtt holds for an ID the walk leaves out: its stand-in's resource ID, or 0 (the dummy). Caller holds g_rmu
static uint64_t pool_stand(int id_, int dtt) {
    treg_t *r = &g_treg[id_];
    if (!r->stand && !r->stand_no && g_walk_over && stand_on()) {
        stand_frame_sync();
        if (stand_budget_ok()) g_stand_frame_n += (unsigned)stand_make(id_);
        else if (id_ < (int)(POOL_SEEN_WORDS * 32) && !(g_stand_todo[id_ >> 5] >> (id_ & 31) & 1)) { g_stand_todo[id_ >> 5] |= 1u << (id_ & 31); g_stand_todo_n++; }
    }
    return r->stand && r->stand_tt1 - 1 == dtt ? r->stand_rid : 0;
}
static id<MTLBuffer> pool_patch_take(const pool_snap *q);
static void pool_table_give(id<MTLBuffer> b, int k, uint64_t lpos);
static id<MTLTexture> pool_buffer_view(int tid, id<MTLTexture> t, int dpf, uint64_t *rid);
// Writes one entry into a live pool table via copy-on-write: forks q->buf at most once per scan (tracked in *forked) through the spare/replay pool so an in-flight submission reading the old
// buffer never sees a newly created texture or stand-in heap that is not resident for that submission yet. Caller holds g_rmu
static void pool_snap_set_ex(pool_snap *q, uint32_t at, uint64_t val, uint32_t lead, int is_tbuf, uint32_t *forked) {
    uint32_t nn = *(const uint32_t *)q->buf.contents;
    size_t lead_off = DMSH_POOL_HEAD + 8 * (size_t)(nn + 1);
    uint64_t *e = (uint64_t *)((uint8_t *)q->buf.contents + DMSH_POOL_HEAD);
    uint32_t *leads = is_tbuf ? (uint32_t *)(void *)((uint8_t *)q->buf.contents + lead_off) : NULL;
    if (e[at] == val && (!leads || leads[at] == lead)) return;
    int k = (int)(q - g_psnap);
    if (!(*forked & (1u << k)) && q->handed_out) {
        id<MTLBuffer> b = pool_patch_take(q);
        if (!b) return;
        uint64_t lpos = g_plog[k].n;
        pool_table_give(q->buf, k, lpos);
        q->buf = b; q->gpu = b.gpuAddress; q->handed_out = 0;
        g_psnap_gen++; g_tex_snap_gen++;
        *forked |= 1u << k;
        e = (uint64_t *)((uint8_t *)b.contents + DMSH_POOL_HEAD);
        leads = is_tbuf ? (uint32_t *)(void *)((uint8_t *)b.contents + lead_off) : NULL;
    }
    e[at] = val;
    if (leads) leads[at] = lead;
    plog_add_lead(q, at, val, lead);
}
static inline void pool_snap_set(pool_snap *q, uint32_t at, uint64_t val, uint32_t *forked) {
    pool_snap_set_ex(q, at, val, 0xffffffffu, 0, forked);
}
// The stand-ins that waited (pool_stand), into the tables via copy-on-write where the entry is still the dummy. Once a submission; caller holds g_rmu
static void pool_stand_scan(uint32_t *forked) {
    stand_frame_sync();
    unsigned words = MIN((unsigned)g_ntreg / 32 + 1, (unsigned)POOL_SEEN_WORDS);
    for (unsigned i = 0; i < words && g_stand_todo_n && stand_budget_ok(); i++)
        for (uint32_t bits = g_stand_todo[i]; bits && stand_budget_ok(); bits &= bits - 1) {
            int b = __builtin_ctz(bits), id_ = (int)i * 32 + b;
            g_stand_todo[i] &= ~(1u << b); g_stand_todo_n--;   // NOLINT(clang-analyzer-core.BitwiseShift): bits is nonzero, so ctz returns 0..31
            if (id_ < 0 || id_ >= g_ntreg) continue;
            treg_t *r = &g_treg[id_];
            if (!r->ok || r->gone || r->view || r->stand || r->stand_no || !tex_storage_live(&r->t) || pool_unwritten_target(&r->t) || tex_already_made(&r->t)) continue;
            if (!stand_make(id_)) continue;
            g_stand_frame_n++;
            for (int k = 0; k < POOL_SNAPS; k++) { pool_snap *q = &g_psnap[k]; int at = id_ - q->base;
                if (!q->buf || q->samp || at < 0 || (uint32_t)at >= *(uint32_t *)q->buf.contents || q->dtt != r->stand_tt1 - 1) continue;
                if (q->dtt == MTLTextureTypeTextureBuffer) continue;
                uint64_t *e = (uint64_t *)((uint8_t *)q->buf.contents + DMSH_POOL_HEAD);
                if (e[at] == e[*(uint32_t *)q->buf.contents]) pool_snap_set(q, (uint32_t)at, r->stand_rid, forked); }
        }
}
// A first read of an ID whose texture is not made: what it found. DM_NVN_POOL_FIRST=1 logs each (up to 32 a frame); the totals go to the log every 300 frames in which they changed
static void pool_first_read(int id_, uint64_t f) {
    if (id_ < 0 || id_ >= g_ntreg || !g_treg[id_].ok || g_treg[id_].gone) return;
    treg_t *r = &g_treg[id_]; const tex_t *t = &r->t;
    if (r->view || !tex_storage_live(t) || pool_unwritten_target(t) || tex_already_made(t)) return;
    int log_on = pool_first_log(), stale = 0;
    if (r->stand && log_on) { unsigned s0, ns; MTLTextureType tt; stand_shape sh; uint64_t sum = 0; stale = !stand_layers(r, &s0, &ns, &tt) || !stand_shape_of(t, &sh) || !stand_fill(t, &sh, s0, ns, nil, &sum) || sum != r->stand_sum; }
    if (r->stand) { g_first_stand++; g_first_stale += (unsigned)stale; } else { g_first_dummy++; g_first_dummy_big += pool_tex_size(t) >= (256u << 10); }
    static uint64_t lf = ~0ull; static int ln; if (f != lf) { lf = f; ln = 0; }
    if (log_on && ln++ < 32)
        MLOG("[pool] frame %llu: texture ID %d read before its texture was made, found %s: ser=%llu %ux%u format %#x target %d levels %u flags %#x, %llu KB, registered %llu frames before; view %d (format %d:%#x levels %d:%u+%u layers %d:%u+%u target %d:%d swizzle %d)",
             (unsigned long long)f, id_, r->stand ? (stale ? "its stand-in, written since" : "its stand-in") : r->stand_no == STAND_WAIT ? "the dummy (its stand-in waits for a mapping)" : r->stand_no ? "the dummy (no stand-in for it)" : "the dummy", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format, t->d.target, t->d.levels, t->d.flags,
             (unsigned long long)(pool_tex_size(t) >> 10), (unsigned long long)(f - r->reg_frame), r->has_v, r->v.set_format, r->v.format, r->v.set_levels, r->v.base_level, r->v.nlevels, r->v.set_layers, r->v.min_layer, r->v.nlayers, r->v.set_target, r->v.target, r->v.set_swizzle);
}
static int g_seen_todo_any;
static uint32_t g_seen_stamp_tu;
static uint64_t g_seen_ghost_frame = ~0ull;
static void pool_seen_scan(void) {
    if (!g_seen_buf || g_seen_sub == g_sub_serial) return;
    g_seen_sub = g_sub_serial;
    uint32_t forked = 0;
    uint64_t f = atomic_load(&g_cur_frame); if (f != g_walk_frame) { g_walk_frame = f; g_walk_spent = 0; g_walk_req = 0; }
    if (g_stand_todo_n) pool_stand_scan(&forked);
    { static uint64_t at, was; uint64_t now = g_stand_made + g_first_stand + g_first_dummy;   // the totals, every 300 frames in which they changed
      if (f >= at + 300 && now != was) { at = f; was = now;
          MLOG("pool stand-ins up to frame %llu: %llu made in %.1f ms (%llu of them a level cut down, %llu in a sparse pool; %llu of a sparse pool not made: a page unmapped), %llu gave way to their texture, %llu held now in %d heaps of %u MB (%llu not made: the heaps were full), %u waiting; first reads of a texture not made found a stand-in %llu times%s and the dummy %llu times (%llu of them textures of 256 KB or more)",
               (unsigned long long)f, (unsigned long long)g_stand_made, g_stand_ns / 1e6, (unsigned long long)g_stand_picked, (unsigned long long)g_stand_sparse, (unsigned long long)g_stand_sparse_unmapped, (unsigned long long)g_stand_done, (unsigned long long)g_stand_live, g_nstand_heap, (unsigned)(STAND_HEAP >> 20), (unsigned long long)g_stand_full, g_stand_todo_n, (unsigned long long)g_first_stand,
               g_first_stale ? [NSString stringWithFormat:@" (%llu written since the stand-in was made)", (unsigned long long)g_first_stale].UTF8String : "", (unsigned long long)g_first_dummy, (unsigned long long)g_first_dummy_big); } }
    const uint32_t *w = (const uint32_t *)g_seen_buf.contents; unsigned words = MIN((unsigned)g_ntreg / 32 + 1, (unsigned)POOL_SEEN_WORDS);
    unsigned words64 = (words + 1u) >> 1;
    int touch_ghost = own_ghost_any();
    // g_tu_now ticks at 10 Hz (deciseconds) and ghost_trim checks frame age only above NGHOST.
    // Within the same decisecond (and same frame when ghosts exceed NGHOST), bits already folded into
    // g_seen_typed have already stamped g_treg[id].used and ghost LRU, so skip unchanged 64-bit words.
    int stamp_all = (g_tu_now != g_seen_stamp_tu) || (touch_ghost && own_ghost_over_cap() && f != g_seen_ghost_frame);
    if (stamp_all) {
        g_seen_stamp_tu = g_tu_now;
        if (touch_ghost) g_seen_ghost_frame = f;
    }
    uint64_t gtouch_stack[64], *gtouch = gtouch_stack;
    size_t ngtouch = 0, gtouch_cap = sizeof gtouch_stack / sizeof gtouch_stack[0];
    // Scan each type section sequentially in 64-bit chunks so empty words skip 64 IDs at a time with no 64 KB cross-section L1 set aliasing.
    uint32_t fresh_words_stack[64]; uint32_t *fresh_words = fresh_words_stack;
    size_t nfresh_w = 0, fresh_w_cap = sizeof fresh_words_stack / sizeof fresh_words_stack[0];
    for (unsigned s_ = 0; s_ < POOL_SEEN_TYPES; s_++) {
        const uint64_t *w64 = (const uint64_t *)(const void *)(w + s_ * POOL_SEEN_WORDS);
        const uint64_t *t64 = (const uint64_t *)(const void *)g_seen_typed[s_];
        for (unsigned j = 0; j < words64; j++) {
            uint64_t v = w64[j];
            if (!v) continue;
            if (!stamp_all && !(v & ~t64[j])) continue;
            for (unsigned h = 0; h < 2; h++) {
                unsigned i = j * 2u + h;
                if (i >= words) break;
                uint32_t g = (uint32_t)(h ? (v >> 32) : v);
                if (!g) continue;
                uint32_t typed_new = g & ~g_seen_typed[s_][i];
                if (!stamp_all && !typed_new) continue;
                if (typed_new) {
                    g_seen_typed[s_][i] |= typed_new;
                    uint32_t retype = typed_new & g_seen_done[i];
                    if (retype) { g_seen_todo[i] |= retype; g_seen_todo_any = 1; }
                }
                uint32_t fresh = g & ~g_seen_done[i];
                if (fresh) {
                    g_seen_done[i] |= fresh; g_seen_todo[i] |= fresh; g_seen_todo_any = 1;
                    for (uint32_t bits = fresh; bits; bits &= bits - 1) {
                        int id_ = (int)i * 32 + __builtin_ctz(bits);
                        pool_ds_note(id_); pool_first_read(id_, f);
                    }
                    if (nfresh_w == fresh_w_cap) {
                        size_t nc = fresh_w_cap * 2;
                        uint32_t *nb = fresh_words == fresh_words_stack ? malloc(nc * sizeof *nb) : realloc(fresh_words, nc * sizeof *nb);
                        if (nb) { if (fresh_words == fresh_words_stack) memcpy(nb, fresh_words_stack, nfresh_w * sizeof *nb); fresh_words = nb; fresh_w_cap = nc; }
                    }
                    if (nfresh_w < fresh_w_cap) fresh_words[nfresh_w++] = i;
                }
                uint32_t stamp = stamp_all ? g : (typed_new | fresh);
                for (uint32_t bits = stamp; bits; bits &= bits - 1) {
                    int id_ = (int)i * 32 + __builtin_ctz(bits);
                    if (id_ >= g_ntreg) continue;
                    g_treg[id_].used = g_tu_now;
                    if (touch_ghost && g_treg[id_].ok && g_treg[id_].retired && g_treg[id_].t.serial) {
                        if (ngtouch == gtouch_cap) {
                            size_t nc = gtouch_cap * 2;
                            uint64_t *nb = gtouch == gtouch_stack ? malloc(nc * sizeof *nb) : realloc(gtouch, nc * sizeof *nb);
                            if (nb) { if (gtouch == gtouch_stack) memcpy(nb, gtouch_stack, ngtouch * sizeof *nb); gtouch = nb; gtouch_cap = nc; }
                        }
                        if (ngtouch < gtouch_cap) gtouch[ngtouch++] = g_treg[id_].t.serial;
                    }
                }
            }
        }
    }
    if (g_seen_todo_any) {
        int budget_hit = 0;
        const uint64_t *t64 = (const uint64_t *)(const void *)g_seen_todo;
        for (unsigned j = 0; j < words64 && !budget_hit; j++) {
            if (!t64[j]) continue;
            for (unsigned h = 0; h < 2 && !budget_hit; h++) {
                unsigned i = j * 2u + h;
                if (i >= words || !g_seen_todo[i]) continue;
                int word_fresh = 0;
                for (size_t fi = 0; fi < nfresh_w; fi++) if (fresh_words[fi] == i) { word_fresh = 1; break; }
                for (uint32_t bits = g_seen_todo[i]; bits; bits &= bits - 1) {
                    int b = __builtin_ctz(bits), id_ = (int)i * 32 + b;
                    if (id_ < 0 || id_ >= g_ntreg || !g_treg[id_].ok || g_treg[id_].gone || (!g_treg[id_].view && !tex_storage_live(&g_treg[id_].t))) { g_seen_todo[i] &= ~(1u << b); continue; } // NOLINT(clang-analyzer-core.BitwiseShift): bits is nonzero, so ctz returns 0..31
                    int made = g_treg[id_].view != NULL || tex_already_made(&g_treg[id_].t);
                    if (!made && (g_treg[id_].t.d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) && g_treg[id_].t.serial && !tex_from_storage(&g_treg[id_].t)) { g_seen_todo[i] &= ~(1u << b); continue; }
                    if (!made) { if (word_fresh) pool_mark_warm(1); if (g_walk_req >= POOL_REQ_BYTES) { budget_hit = 1; break; } g_walk_req += pool_tex_size(&g_treg[id_].t); }
                    g_seen_todo[i] &= ~(1u << b);
                    void *tv = NULL; uint64_t tr = tex_fast_rid(id_, &tv); if (!tv || !tr) continue;
                    g_treg[id_].evicted = 0;
                    if (!treg_fam_pool_ok(id_, (__bridge id<MTLTexture>)tv, g_treg[id_].t.serial)) continue;
                    MTLTextureType tt = ((__bridge id<MTLTexture>)tv).textureType;
                    int sub_trans = g_treg[id_].retired && g_treg[id_].transient_sub == g_sub_serial;
                    int ret_trans = g_treg[id_].retired && g_treg[id_].view != NULL;
                    for (int k = 0; k < POOL_SNAPS; k++) { pool_snap *q = &g_psnap[k]; int at = id_ - q->base;
                        if (!q->buf || q->samp || at < 0 || (uint32_t)at >= *(uint32_t *)q->buf.contents) continue;
                        uint64_t er = tr;
                        if ((MTLTextureType)q->dtt != tt) {   // a table of another type: a view when a shader read the ID through its type (pool_fit)
                            if (q->dtt == MTLTextureTypeTextureBuffer || !pool_seen_t(id_, q->dtt)) continue;
                            er = pool_bridge_pair((int)tt, q->dtt) ? pool_fit(id_, (__bridge id<MTLTexture>)tv, q->dtt) : 0;
                            if (!er) { pool_type_note(id_, (int)tt, q->dtt); continue; } }
                        if (q->dtt == MTLTextureTypeTextureBuffer) {
                            uint64_t br = er;
                            id<MTLTexture> bv = pool_buffer_view(id_, (__bridge id<MTLTexture>)tv, q->dpf, &br);
                            if (!bv) continue;
                            pool_snap_set_ex(q, (uint32_t)at, br, tbuf_lead(id_, bv), 1, &forked);
                        } else {
                            pool_snap_set(q, (uint32_t)at, er, &forked);
                        }
                        treg_sampled_pkg_add(id_);
                        if (sub_trans) { ids_push(&q->trans, id_); if (!q->sub) q->sub = g_sub_serial; }
                        if (ret_trans && !q->trans_gen) q->trans_gen = g_treg_trans_gen; }
                }
            }
        }
        if (!budget_hit) g_seen_todo_any = 0;
    }
    if (fresh_words != fresh_words_stack) free(fresh_words);
    if (ngtouch) own_ghost_touch_batch(gtouch, ngtouch);
    if (gtouch != gtouch_stack) free(gtouch);
}
// The tables' spare buffers. A table a new walk replaced, or the buffer a patch left, is used again once the submission that may read it has completed, the last segment's fence covering every
// segment before it: a new buffer each time meant an allocation, a residency add and remove, and a kernel call or more each way, about 3 a frame in Ocarina of Time. Sizes round up to 64 KB, as a
// pool grows by a few IDs at a time (the idea is from PR 1428).
// A patched table goes into another buffer, as draws already encoded read the old one: copying the whole table was about 5 MB a frame in Ocarina of Time (16-24 patches a frame of its
// 33,025-entry tables in Kokiri Forest, 0.13-0.18 ms of the submit thread on an M6 against 0.015-0.025 with spares; PR #2663). So the buffer a patch leaves names its table, that table's build and the log position it holds (g_plog): a later patch of the table takes its finished
// spare furthest along and writes the entries logged since, and copies the table whole only when it has none, or the log has moved past them. A table built whole takes a spare of no live
// table first. The spares hold at most POOL_SPARE_BYTES together; past that the oldest go. 16 MB holds about 50 of that game's 320 KB tables, enough for its patches
// over the frames in flight: 8 MB took a spare for 85-90% of them, 4 MB for about half, slower than copying, as its copies found no finished buffer and allocated one
enum { POOL_SPARE_MAX = 96, POOL_SPARE_BYTES = 16 << 20 };
static size_t g_pool_spare_cap = POOL_SPARE_BYTES;   // a variable for t_pool_replay
typedef struct { __strong id<MTLBuffer> buf; uint64_t fence, build, lpos; int k; } pool_spare;   // k: log slot (0..POOL_SNAPS-1 sampled, POOL_SNAPS.. image) of build whose state at log position lpos it holds; -1 none
static pool_spare g_pool_spare[POOL_SPARE_MAX]; static int g_npool_spare; static uint64_t g_pool_spare_bytes, g_pool_made, g_pool_reused;
// Patches: into a spare of their own table, the entries that took, copied whole because the table had no spare of its own, none finished or the log had moved past them; the time they took
static uint64_t g_stat_pool_replayed, g_stat_pool_replay_n, g_stat_pool_copied[3], g_stat_pool_take_ns;
static int spare_live(const pool_spare *s) { return s->k >= 0 && s->k < POOL_LOG_SLOTS && g_plog[s->k].build == s->build; }
static id<MTLBuffer> spare_out(int i) { if (i < 0 || i >= g_npool_spare || g_npool_spare > POOL_SPARE_MAX) return nil; id<MTLBuffer> b = g_pool_spare[i].buf; g_pool_spare_bytes -= b.length; g_pool_spare[i] = g_pool_spare[--g_npool_spare]; g_pool_spare[g_npool_spare].buf = nil; return b; }
static int g_pool_table_fail;   // test hook: fail the next N new-buffer allocations in pool_table_take (< 0: fail all)
static id<MTLBuffer> pool_table_take(size_t need) {
    size_t len = (need + 0xffff) & ~(size_t)0xffff; uint64_t done = g_done; int o = -1;
    for (int i = 0; i < g_npool_spare; i++) { const pool_spare *s = &g_pool_spare[i];
        if (s->fence > done || s->buf.length != len) continue;
        if (o < 0 || (spare_live(&g_pool_spare[o]) && !spare_live(s)) || (spare_live(&g_pool_spare[o]) == spare_live(s) && s->fence < g_pool_spare[o].fence)) o = i; }
    if (o >= 0) { g_pool_reused++; return spare_out(o); }
    if (__builtin_expect(g_pool_table_fail != 0, 0)) {
        if (g_pool_table_fail > 0) g_pool_table_fail--;
        return nil;
    }
    id<MTLBuffer> b = [g_dev newBufferWithLength:len options:MTLResourceStorageModeShared];
    if (b) { res_add(b); g_pool_made++; }
    return b;
}
static id<MTLTexture> dummy_img_atomic(int dtt, int dpf, int wide);
// Valid 0-entry fallback tables (n = 0, valid seen/bias/lead and dummy/sink resource ID at e[0]) for pool_walk and img_pool_gpu when pool_table_take fails and no resident table stands.
// Backed by one pre-allocated shared buffer so fallback does not depend on allocating a new Metal buffer during memory pressure. Caller holds g_rmu.
enum { POOL_FALLBACK_STRIDE = 32, POOL_FALLBACK_SLOTS = 1 + DMY_NT * 4 + DMY_NT * 4 * 3 };
static __strong id<MTLBuffer> g_pool_fallback_buf;
static uint8_t g_pool_fallback_ready[POOL_FALLBACK_SLOTS];
static void pool_fallback_init(void) {
    if (g_pool_fallback_buf) return;
    g_pool_fallback_buf = [g_dev newBufferWithLength:POOL_FALLBACK_SLOTS * POOL_FALLBACK_STRIDE options:MTLResourceStorageModeShared];
    if (!g_pool_fallback_buf) MDIE("failed to create pool fallback buffer");
    res_add(g_pool_fallback_buf);
}
static id<MTLBuffer> g_img_seen_buf;   // GPU-written bitmap for writable non-buffer bindless image pools (dm_pool_mark): catches untyped writes to compressed-alias textures
static uint64_t img_seen_gpu(void) {
    if (!g_img_seen_buf) {
        g_img_seen_buf = [g_dev newBufferWithLength:POOL_SEEN_WORDS * 4 options:MTLResourceStorageModeShared];
        if (!g_img_seen_buf) MDIE("cannot allocate image pool write bitmap");
        memset(g_img_seen_buf.contents, 0, POOL_SEEN_WORDS * 4);
        res_add(g_img_seen_buf);
    }
    return g_img_seen_buf.gpuAddress;
}
static uint64_t pool_fallback_table(int samp, int img, int dtt, int dpf, int atom, __unsafe_unretained id<MTLBuffer> *out) {
    unsigned udtt = (unsigned)dtt % DMY_NT, udpf = (unsigned)dpf & 3u, uatom = (unsigned)atom < 3u ? (unsigned)atom : 0u;
    unsigned slot = samp ? 0u : !img ? 1u + udtt * 4u + udpf : 1u + DMY_NT * 4u + (udtt * 4u + udpf) * 3u + uatom;
    if (!g_pool_fallback_buf) pool_fallback_init();
    if (!g_pool_fallback_ready[slot]) {
        uint64_t dummy = samp ? dummy_samp_rid()
            : img ? (atom ? dummy_img_atomic(dtt, dpf, atom == 2).gpuResourceID._impl : dummy_img(dtt, dpf).gpuResourceID._impl)
            : dtt == MTLTextureTypeTextureBuffer ? (dummy_tbuf(dpf) ? g_dummy_tbuf_rid[udpf] : 0)
            : (dummy_tex(dtt, dpf) ? g_dummy_tex_rid[udtt][udpf] : 0);
        uint64_t seen = !samp && !img ? pool_seen_gpu_t(dtt) : (!samp && img && dtt != MTLTextureTypeTextureBuffer ? img_seen_gpu() : 0);
        if (!dummy || (!samp && !img && !seen)) MDIE("cannot allocate fallback pool table resources");
        uint8_t *c = (uint8_t *)g_pool_fallback_buf.contents + (size_t)slot * POOL_FALLBACK_STRIDE;
        memset(c, 0, POOL_FALLBACK_STRIDE);
        if (!samp && dtt == MTLTextureTypeTextureBuffer) {
            *(uint32_t *)(void *)(c + DMSH_POOL_BIAS) = DMSH_POOL_HEAD + 8u;
            *(uint32_t *)(void *)(c + DMSH_POOL_HEAD + 8u) = img ? 0u : 0xffffffffu;
        }
        if (seen) *(uint64_t *)(void *)(c + 8) = seen;
        *(uint64_t *)(void *)(c + DMSH_POOL_HEAD) = dummy;
        g_pool_fallback_ready[slot] = 1;
    }
    *out = g_pool_fallback_buf;
    return g_pool_fallback_buf.gpuAddress + (uint64_t)slot * POOL_FALLBACK_STRIDE;
}
static size_t img_pool_table_bytes(void);
static size_t pool_spare_limit(void) {
    if (g_pool_spare_cap != POOL_SPARE_BYTES) return g_pool_spare_cap;
#if !TARGET_OS_IPHONE
    uint64_t used = img_pool_table_bytes();
    for (int k = 0; k < POOL_SNAPS; k++) if (g_psnap[k].buf) used += g_psnap[k].buf.length;
    if (used * 3 > POOL_SPARE_BYTES) return (size_t)MIN(used * 3, (uint64_t)(256 << 20));
#endif
    return g_pool_spare_cap;
}
static void pool_table_give(id<MTLBuffer> b, int k, uint64_t lpos) {   // k: log slot (g_plog) whose current build b holds at log position lpos; -1 none
    if (!b) return;
    size_t cap = pool_spare_limit();
    uint64_t done = g_done;
    // Evict dead-table spares first, then excess finished spares of a live table (keeping 1 finished spare per live table ready for immediate reuse),
    // then in-flight spares (which must wait in g_deferred anyway), and only last a table's sole finished spare. Evicting oldest fence first
    // destroyed finished spares before in-flight ones and caused pool_patch_take to allocate a new buffer on every patch.
    while (g_npool_spare > 0 && (g_npool_spare >= POOL_SPARE_MAX || g_pool_spare_bytes + b.length > cap)) {
        int fin_cnt[POOL_LOG_SLOTS] = {0};
        for (int i = 0; i < g_npool_spare; i++) {
            const pool_spare *s = &g_pool_spare[i];
            if (s->fence <= done && spare_live(s)) fin_cnt[s->k]++;
        }
        int o = 0, best_pri = 4;
        for (int i = 0; i < g_npool_spare; i++) {
            const pool_spare *s = &g_pool_spare[i];
            int live = spare_live(s), fin = s->fence <= done;
            int pri = !live ? 0 : (fin && fin_cnt[s->k] > 1) ? 1 : !fin ? 2 : 3;
            if (pri < best_pri || (pri == best_pri && s->fence < g_pool_spare[o].fence)) { o = i; best_pri = pri; }
        }
        defer_obj_release(spare_out(o));
    }
    if (b.length > cap) { defer_obj_release(b); return; }
    g_pool_spare[g_npool_spare] = (pool_spare){b, g_fence + 1, (k >= 0 && k < POOL_LOG_SLOTS) ? g_plog[k].build : 0, lpos, k}; g_pool_spare_bytes += b.length; g_npool_spare++;
}
// A buffer for the next version of table slot k, holding what cur_buf holds now (the patch writes its entries after): its finished spare furthest along, brought up to date from the log, or a copy
static id<MTLBuffer> pool_patch_take_k(int k, id<MTLBuffer> cur_buf, int has_lead) {
    uint64_t t0 = mach_absolute_time(), done = g_done, ln = g_plog[k].n; int o = -1, own = 0, fin = 0;
    for (int i = 0; i < g_npool_spare; i++) { const pool_spare *s = &g_pool_spare[i];
        if (s->k != k || s->build != g_plog[k].build || s->buf.length != cur_buf.length) continue;
        own = 1; if (s->fence > done) continue;
        fin = 1; if (ln - s->lpos > g_plog[k].cap) continue;
        if (o < 0 || s->lpos > g_pool_spare[o].lpos) o = i; }
    id<MTLBuffer> b;
    if (o < 0) { b = pool_table_take(cur_buf.length); if (b) { g_stat_pool_copied[!own ? 0 : !fin ? 1 : 2]++; memcpy(b.contents, cur_buf.contents, cur_buf.length); } }
    else {
        uint64_t from = g_pool_spare[o].lpos; b = spare_out(o); g_pool_reused++;
        uint64_t *e = (uint64_t *)((uint8_t *)b.contents + DMSH_POOL_HEAD); const uint32_t *at = g_plog[k].at; const uint64_t *v = g_plog[k].v; uint32_t cap = g_plog[k].cap;
        uint32_t nn = *(const uint32_t *)cur_buf.contents;
        uint32_t *bleads = (has_lead && g_plog[k].lead)
            ? (uint32_t *)(void *)((uint8_t *)b.contents + DMSH_POOL_HEAD + 8 * (size_t)(nn + 1)) : NULL;
        const uint32_t *l = g_plog[k].lead;
        memcpy(b.contents, cur_buf.contents, DMSH_POOL_HEAD);   // the head: the bound and the read bitmap's address
        for (uint64_t j = from; j < ln; j++) {
            uint32_t idx = at[j % cap];
            e[idx] = v[j % cap];
            if (bleads) bleads[idx] = l[j % cap];
        }
        g_stat_pool_replayed++; g_stat_pool_replay_n += ln - from;
    }
    g_stat_pool_take_ns += mach_absolute_time() - t0;   // ticks: mtl_pool_stats converts
    return b;
}
static id<MTLBuffer> pool_patch_take(const pool_snap *q) {
    return pool_patch_take_k((int)(q - g_psnap), q->buf, !q->samp && q->dtt == MTLTextureTypeTextureBuffer);
}
// The power line's pool table counts (hle_nvn.c): builds, their time (us), patched, kept, of those over pool changes and over a new submission; patches into a spare of their own and the entries
// that took, patches copied whole (no spare of their own, none finished, the log past them), the patches' copy and replay time (us); the bytes of the tables' buffers in use and spare
void mtl_pool_stats(uint64_t s[POOL_STATS]) {
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    // The power line (hle_nvn.c power_line) calls this on the game's present thread, while the thread that encodes (the encoding thread, or the submit thread) replaces each
    // table's buffer in its walks (pool_walk, pool_snap_set) and lets the one before go, under g_rmu: read the tables and the walk's counts under it too. Unlocked, the read
    // could message a buffer just released (issue #3300)
    os_unfair_lock_lock(&g_rmu);
    uint64_t used = 0; for (int k = 0; k < POOL_SNAPS; k++) if (g_psnap[k].buf) used += g_psnap[k].buf.length;
    uint64_t v[POOL_STATS] = {g_stat_pool_builds, (uint64_t)(g_stat_pool_ms * 1000), g_stat_pool_patched, g_stat_pool_kept, g_stat_pool_pchg, g_stat_pool_schg, g_stat_pool_replayed, g_stat_pool_replay_n,
        g_stat_pool_copied[0], g_stat_pool_copied[1], g_stat_pool_copied[2], g_stat_pool_take_ns * tb.numer / tb.denom / 1000, used, g_pool_spare_bytes};
    os_unfair_lock_unlock(&g_rmu);
    memcpy(s, v, sizeof v);
}
// One entry of a pool table, as the walk takes it: the resource ID of what the ID holds (0: nothing of the type, or a texture not made). gone counts IDs without storage, and *dead is set for
// one whose storage does not exist (yet): one marked gone stays so until it is registered again, which is noted. left / left_req count the textures past limit (what this frame may still
// make) and those of them a shader read. *transient is set for a view of a retired registration, which goes at the end of this submission. Caller holds g_rmu
static id<MTLTexture> pool_buffer_view(int tid, id<MTLTexture> t, int dpf, uint64_t *rid) {
    if (mtl_pf_dpf(t.pixelFormat) == dpf) return t;
    MTLPixelFormat pf = tbuf_view_format(t.pixelFormat, dpf);
    if (mtl_pf_dpf(pf) != dpf) return nil;
    id<MTLTexture> root = t;
    while (root.parentTexture) root = root.parentTexture;
    treg_t *r = &g_treg[tid];
    const int k = 4;
    if (r->palt[k] && r->palt_of[k] == (__bridge void *)root) {
        *rid = r->palt_rid[k];
        return (__bridge id<MTLTexture>)r->palt[k];
    }
    id<MTLTexture> v = [root newTextureViewWithPixelFormat:pf textureType:MTLTextureTypeTextureBuffer levels:NSMakeRange(0, 1)
        slices:NSMakeRange(0, 1) swizzle:t.swizzle];
    if (!v) return nil;
    if (r->palt[k]) { defer_obj_unref((__bridge id)r->palt[k]); CFRelease(r->palt[k]); }
    r->palt[k] = (void *)CFBridgingRetain(v);
    r->palt_of[k] = (__bridge void *)root;
    r->palt_rid[k] = *rid = v.gpuResourceID._impl;
    return v;
}
// Mapped single-level (levels <= 1) 2D textures in sparse virtual pools (UI icon sheets, sprite atlases, fonts) have no mip tail for a coarse
// stand-in: above STAND_SPARSE_GATHER (256 KB) pool_stand returns the 1x1 transparent dummy, and below it STAND_PICK decimates level 0 to 4 KB.
// A one-shot atlas/UI bake that samples one on its first read (e.g., Cyberpunk 2077's dynamic item icon atlas, issue #4275) permanently bakes blank
// or smudged pixels into its cached render target. Unlike non-sparse pools where games pre-register gigabytes of unread textures (Ocarina of Time),
// sparse virtual textures only have physical pages mapped once streamed in; upload mapped ones up front past pool_budget() under POOL_REQ_BYTES
// while residency headroom is healthy (treg_sparse_notes re-notifies unmapped ones once their pages are mapped).
enum { POOL_SINGLE_LEVEL_MAX = 16u << 20 };
static int pool_single_level_eager(const treg_t *r, int dtt) {
    const tex_t *t = &r->t;
    if (!g_walk_over || dtt != MTLTextureType2D || r->evicted || t->d.levels > 1 || t->d.samples > 1) return 0;
    if (!t->pool || !nvn_sparse_pool(t->pool)) return 0;
    if (fmt_depth(t->d.format) || (t->d.flags & (NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_VIDEO_DECODE))) return 0;
    int tgt = tex_reg_target(r);
    if (tgt != NVN_TEXTURE_TARGET_2D && tgt != NVN_TEXTURE_TARGET_RECTANGLE) return 0;
    if (!t->L.size || t->L.size > POOL_SINGLE_LEVEL_MAX) return 0;
    if (!tex_from_storage(t)) return 0;
    if (!fmt_compressed(t->d.format) && !t->has_layout && !tex_cpu_written(t)) return 0;
    if (res_budget_pressure(res_alloc_bytes_total(), g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0) >= 1) return 0;
    return nvn_sparse_mapped(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size);
}
// Single-lock g_smu probe for pool_entry(!r->view): replaces up to 4 separate g_smu lock acquisitions + duplicate tex_alias_key computations.
static void pool_entry_probe(const tex_t *t, int sparse, int need_shared, int want_overlap, int *has_ser, int *has_shared, int *has_overlap) {
    alias_key ak;
    const int have_pool = need_shared && t->pool != NULL;
    if (have_pool) ak = tex_alias_key(t);
    os_unfair_lock_lock(&g_smu);
    int ser = t->serial ? own_peek_ref_locked(t->serial) != NULL : 0;
    int sh = 0, ov = 0;
    if (have_pool) {
        sh = (!sparse && pkg_shared_locked(t, &ak) != nil) || own_alias_has_any_locked(&ak, srgb_twins(ak.d.format));
        if (want_overlap && !ser && !sh) ov = own_alias_overlaps_locked(&ak);
    }
    os_unfair_lock_unlock(&g_smu);
    *has_ser = ser; *has_shared = sh; *has_overlap = ov;
}
// A live NVN_TEXTURE_TARGET_BUFFER with no materialized Metal texture yet (evicted until first shader read, or all sparse pages unmapped)
// still belongs to the buffer pool, not the 2D table: returning dummy_tbuf with lead = 0 keeps dm_pool_read_1d on the buffer path
// (reads 0 and marks MTLTextureTypeTextureBuffer so pool_seen_scan wakes an evicted buffer without polluting the 2D seen bitmap).
static uint64_t pool_tbuf_deferred(const treg_t *r, int dtt, int dpf, uint32_t *lead) {
    if (dtt != MTLTextureTypeTextureBuffer || r->t.d.target != NVN_TEXTURE_TARGET_BUFFER) return 0;
    uint32_t fmt = r->has_v && r->v.set_format ? r->v.format : r->t.d.format;
    uint32_t mpf = 0;
    if (!nvn_fmt_to_mtl(fmt, &mpf, NULL) || !mpf || mtl_pf_dpf((MTLPixelFormat)mpf) != dpf || !dummy_tbuf(dpf)) return 0;
    if (lead) *lead = 0;
    return g_dummy_tbuf_rid[dpf & 3];
}
static uint64_t pool_entry(int samp, int dtt, int dpf, int id_, uint64_t limit, int *gone, int *left, int *left_req, int *transient, int *dead, uint32_t *lead) {
    if (id_ < 0 || (samp && !id_)) return 0;
    if (samp) return id_ < g_nsreg && g_sreg_ok[id_] && samp_fast(id_) ? g_srid[id_] : 0;
    if (id_ >= g_ntreg || !g_treg[id_].ok) return 0;
    const treg_t *r = &g_treg[id_];
    if (dtt == MTLTextureTypeTextureBuffer && r->t.d.target != NVN_TEXTURE_TARGET_BUFFER) return 0;
    if (r->gone) { ++*gone; return 0; }
    if (!r->view && !tex_storage_live(&r->t)) { ++*gone; *dead = 1; return 0; }
    if (r->tt1 && r->tt1 - 1 != dtt && !(pool_bridge_pair(r->tt1 - 1, dtt) && pool_seen_t(id_, dtt))) { pool_type_note(id_, r->tt1 - 1, dtt); return 0; }   // an ID of another texture type, seen before (the table holds only its own type, or a view of an ID read through it: pool_fit): nothing to look up or charge (the idea is from PR 1428)
    if (!r->view) {
        const int sparse = r->t.pool && nvn_sparse_pool(r->t.pool);
        const int is_buf = r->t.d.target == NVN_TEXTURE_TARGET_BUFFER;
        const int want_ov = r->retired && !is_buf && !fmt_compressed(r->t.d.format) && !tex_from_storage(&r->t);
        const int need_sh = !is_buf || (r->t.d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) || r->evicted;
        int has_ser = 0, has_shared = 0, has_ov = 0;
        pool_entry_probe(&r->t, sparse, need_sh, want_ov, &has_ser, &has_shared, &has_ov);
        if ((r->t.d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) && r->t.serial && !has_ser && !has_shared && !tex_from_storage(&r->t)) return 0;   // dummy until a pass writes it (its new texture is noted: own_note)
        if (want_ov && !has_ser && !has_shared && has_ov) {
            tex_t pair;
            if (!bcp_find(&r->t, &pair)) return 0;   // retired descriptor over storage taken by another description: dummy, without spending walk budget
        }
        if (r->evicted && !pool_seen(id_) && !has_ser && ((r->retired && !is_buf) || !has_shared)) return is_buf ? pool_tbuf_deferred(r, dtt, dpf, lead) : (tex_from_storage(&r->t) ? pool_stand(id_, dtt) : 0);   // freed idle or at memory pressure: made again when a shader reads it (or a pass writes it for GPU-only targets), not up front; non-buffer retired IDs stay deferred even while their backing still lives in g_pkg_share (in-flight deferred release or another view) or g_alias, otherwise pool_walk immediately resurrects ghost-trimmed serials into g_ghost (retired buffer textures stay in g_alias without g_ghost)
        if (!is_buf) {
            if (pool_tex_size(&r->t) > limit && !has_ser && !has_shared) {
                int eager = pool_seen(id_) || pool_single_level_eager(r, dtt);
                if (!(eager && g_walk_req < POOL_REQ_BYTES)) { ++*left; *left_req += eager; return pool_stand(id_, dtt); }   // BUFFER is a live view, with no upload for this budget to defer
                g_walk_spent += pool_tex_size(&r->t); g_walk_req += pool_tex_size(&r->t);
            } else if (!has_shared) {
                g_walk_spent += pool_tex_size(&r->t); if (pool_seen(id_)) g_walk_req += pool_tex_size(&r->t);
            }
        }
    }
    void *tv = NULL; uint8_t vtt = 0; uint64_t tr = tex_fast_rid_meta(id_, &tv, &vtt, NULL);
    if (!tv) {
        if (r->t.pool && nvn_sparse_pool(r->t.pool) && nvn_vpool_unmapped((uint64_t)r->t.mem))
            return pool_tbuf_deferred(r, dtt, dpf, lead);
        return 0;
    }
    if (g_treg[id_].evicted) g_treg[id_].evicted = 0;
    if (!treg_fam_pool_ok(id_, (__bridge id<MTLTexture>)tv, r->t.serial)) return 0;
    MTLTextureType got = (MTLTextureType)vtt; g_treg[id_].tt1 = vtt + 1;
    id<MTLTexture> chk = (__bridge id<MTLTexture>)tv;
    if (got == MTLTextureTypeTextureBuffer && dtt == MTLTextureTypeTextureBuffer) {
        id<MTLTexture> v = pool_buffer_view(id_, chk, dpf, &tr);
        if (!v) return 0;
        chk = v;
        if (lead) *lead = tbuf_lead(id_, v);
    }
    if (dtt == MTLTextureType2D && tex_reg_target(r) == NVN_TEXTURE_TARGET_RECTANGLE && pool_seen(id_))
        RED_ONCE(190, "NVN_TEXTURE_TARGET_RECTANGLE texture ID %d read through a bindless 2D pool: unnormalized coordinates are not supported on unbound sampler pools", id_);
    if (got != (MTLTextureType)dtt) {   // a view when a shader read the ID through this table's type (pool_fit); else the dummy
        uint64_t b = pool_bridge_pair((int)got, dtt) && pool_seen_t(id_, dtt) ? pool_fit(id_, (__bridge id<MTLTexture>)tv, dtt) : 0;
        if (!b) { pool_type_note(id_, (int)got, dtt); return 0; }
        tr = b;
        int lk = pool_lk(dtt);
        if (lk >= 0 && g_treg[id_].palt[lk]) chk = (__bridge id<MTLTexture>)g_treg[id_].palt[lk];
    }
    if (__builtin_expect(g_res_check_on, 0)) res_check(chk, "pool_gpu", id_);
    treg_sampled_pkg_add(id_);
    if (g_treg[id_].retired && g_treg[id_].view) *transient = g_treg[id_].transient_sub == g_sub_serial ? 1 : 2;
    return tr;
}
// Fold shader reads from g_seen_buf onto g_treg[id_].used on the g_tu_now clock (caller holds g_rmu). With clear=1 (tu_pass / tu_tick, once a second), clears the marks already folded
// into g_seen_done / g_seen_typed so the next pass sees only new reads; with clear=0 (pkg_evict_idle), records any unread shader marks right before judging idleness without stealing them from tu_pass
static void seen_stamp_used(uint32_t now, int clear) {
    if (!g_seen_buf) return;
    uint32_t *w = (uint32_t *)g_seen_buf.contents; unsigned words = MIN((unsigned)g_ntreg / 32 + 1, (unsigned)POOL_SEEN_WORDS);
    int touch_ghost = clear && own_ghost_any();
    uint64_t gtouch_stack[64], *gtouch = gtouch_stack;
    size_t ngtouch = 0, gtouch_cap = sizeof gtouch_stack / sizeof gtouch_stack[0];
    for (unsigned s_ = 0; s_ < POOL_SEEN_TYPES; s_++) for (unsigned i = 0; i < words; i++) {
        uint32_t g = w[s_ * POOL_SEEN_WORDS + i]; if (!g) continue;
        for (uint32_t b = g; b; b &= b - 1) {
            int id_ = (int)i * 32 + __builtin_ctz(b);
            if (id_ >= g_ntreg) continue;
            g_treg[id_].used = now;
            if (touch_ghost && g_treg[id_].ok && g_treg[id_].retired && g_treg[id_].t.serial) {
                if (ngtouch == gtouch_cap) {
                    size_t nc = gtouch_cap * 2;
                    uint64_t *nb = gtouch == gtouch_stack ? malloc(nc * sizeof *nb) : realloc(gtouch, nc * sizeof *nb);
                    if (nb) { if (gtouch == gtouch_stack) memcpy(nb, gtouch_stack, ngtouch * sizeof *nb); gtouch = nb; gtouch_cap = nc; }
                }
                if (ngtouch < gtouch_cap) gtouch[ngtouch++] = g_treg[id_].t.serial;
            }
        }
        if (clear) {
            uint32_t clr = g & g_seen_done[i] & g_seen_typed[s_][i];
            if (clr) atomic_fetch_and((_Atomic uint32_t *)w + s_ * POOL_SEEN_WORDS + i, ~clr);
        }
    }
    if (ngtouch) own_ghost_touch_batch(gtouch, ngtouch);
    if (gtouch != gtouch_stack) free(gtouch);
}
// Memory pressure and small-device periodic sweep: the Metal copies of uploaded textures nothing has used for PKG_IDLE_DS (30 s, on the g_tu_now decisecond clock). On NVN such a texture
// costs nothing beyond its pool; here it is a Metal copy, and a game keeps the texture objects of an area it has left (0.6-1.0 GB of Ocarina of Time's residency set on an 8 GB iPhone 17).
// A package (NvPkg) goes when no texture ID naming one of its serials was used for PKG_IDLE_DS (g_treg[i].used: binds, UBO handles, shader pool reads) and nothing resolved it outside a pool
// walk either (used_tu), when it is not placement-sparse (ps) or heap-backed, the GPU never wrote its storage (gws_owned) nor stored writes into it (stored), and no pin, sharing-table entry or
// serial that took its texture over holds it. Whole-uploaded textures in sparse virtual pools (pk->sparse && !pk->ps, including their sparse_view mip view) are eligible and re-upload cleanly on next use. Everything naming the copy lets go together: its serials' entries (live and ghost via own_drop_where_locked), its g_pkg_share entry, each texture
// ID's views, the view cache, and the pool-table entries (marked evicted so a pool walk leaves the ID its stand-in or dummy until a shader reads it; a bind makes it again at once). Submit thread
static _Atomic uint64_t g_evict_n, g_evict_bytes;
static uint64_t pkg_evict_idle(uint32_t idle_ds, unsigned *n_out) { @autoreleasepool {
    unsigned n = 0; uint64_t bytes = 0; uint32_t now = g_tu_now;
    if (n_out) *n_out = 0;
    NSMutableArray<NvPkg *> *pkgs = [NSMutableArray array]; NSHashTable *seen = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    nvn_hmap last = {.klen = sizeof(uintptr_t)};   // package address → newest use + 1
    nvn_hmap byser_m = {.klen = 8}, *byser = &byser_m, *lastp = &last;   // serial → its package (live before ghost), not retained: tables hold them under g_smu
    os_unfair_lock_lock(&g_rmu); os_unfair_lock_lock(&g_smu);
    seen_stamp_used(now, 0);
    own_each_locked(^(uint64_t serial, id o, int ghost) {
        if (![o isKindOfClass:[NvPkg class]]) return;
        if (!ghost || !nvn_hm_get(byser, &serial)) nvn_hm_put(byser, &serial, (__bridge void *)o);
        if ([seen containsObject:o]) return;
        [seen addObject:o]; [pkgs addObject:o]; uintptr_t k = (uintptr_t)(__bridge void *)o; nvn_hm_put(lastp, &k, (void *)(uintptr_t)(((NvPkg *)o)->used_tu + 1ull)); });
    for (int i = 0; i < g_ntreg; i++) { treg_t *r = &g_treg[i]; if (!r->ok || !r->t.serial) continue;
        id o = (__bridge id)nvn_hm_get(byser, &r->t.serial);
        if (!o) continue;
        uintptr_t k = (uintptr_t)(__bridge void *)o, u = (uintptr_t)nvn_hm_get(&last, &k);
        if (u && r->used + 1ull > u) nvn_hm_put(&last, &k, (void *)(uintptr_t)(r->used + 1ull)); }
    os_unfair_lock_unlock(&g_smu); os_unfair_lock_unlock(&g_rmu);
    free(byser_m.keys); free(byser_m.vals);
    NSHashTable *victims = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    memset(g_evict_why, 0, sizeof g_evict_why); g_evict_why[0] = (unsigned)pkgs.count;
    for (NvPkg *pk in pkgs) { uintptr_t k = (uintptr_t)(__bridge void *)pk, u = (uintptr_t)nvn_hm_get(&last, &k);
        uint32_t last_use = u ? (uint32_t)(u - 1) : 0;
        if (!u || now < last_use || now - last_use < idle_ds) { g_evict_why[1]++; continue; }
        if (pk->ps || !pk->tex || pk->tex.heap || !pk->mem || !pk->size) { g_evict_why[2]++; continue; }
        if (pk->stored || pk->movie_gen || gws_owned(pk->mem, pk->mem + pk->size)) { g_evict_why[3]++; continue; }
        [victims addObject:pk]; }
    free(last.keys); free(last.vals);
    if (!victims.count) return 0;
    // Let go of them together. g_rmu before g_smu, as everywhere
    nvn_hmap gone_ser = {.klen = 8};
    os_unfair_lock_lock(&g_rmu); os_unfair_lock_lock(&g_smu);
    { NSUInteger was = victims.count;   // a pin, the sharing table or a serial that took its texture over (cpu_unc_drop) holds it (nvn_owner.m)
      for (NvPkg *pk in victims.allObjects)
          if (tex_object_pinned(pk) || own_shared_locked(pk->tex) || entry_holds((__bridge void *)pk->tex) ||
              (pk->view && (tex_object_pinned(pk->view) || own_shared_locked(pk->view) || entry_holds((__bridge void *)pk->view))) ||
              (pk->twin && (tex_object_pinned(pk->twin) || own_shared_locked(pk->twin) || entry_holds((__bridge void *)pk->twin))))
              [victims removeObject:pk];
      g_evict_why[4] = (unsigned)(was - victims.count); }
    if (!victims.count) { os_unfair_lock_unlock(&g_smu); os_unfair_lock_unlock(&g_rmu); return 0; }
    nvn_hmap *gs = &gone_ser;
    own_drop_where_locked(^int(id o) { return [victims containsObject:o]; }, ^(uint64_t serial) { nvn_hm_put(gs, &serial, (void *)1); });
    for (uint32_t i = 0; i < g_pkg_share.cap; i++) {
        nvn_hmap *pm = g_pkg_share.vals[i]; if (!pm) continue;
        uint32_t ns = 0; alias_key *ks = NULL;
        for (uint32_t j = 0; j < pm->cap; j++) {
            NvPkgRef *r = (__bridge NvPkgRef *)pm->vals[j]; if (!r) continue;
            NvPkg *p = r->pkg; if (!p || ![victims containsObject:p]) continue;
            alias_key *nk = realloc(ks, (ns + 1) * sizeof *ks); if (!nk) break;
            ks = nk; memcpy(&ks[ns++], pm->keys + (size_t)j * pm->klen, sizeof *ks);
        }
        for (uint32_t j = 0; j < ns; j++) hm_del_id(pm, &ks[j]);
        free(ks);
    }
    for (NvPkg *pk in victims) { pk->no_pool = 1; atomic_store_explicit(&pk->wt_ok, 0, memory_order_release); n++; bytes += pk->tex.allocatedSize + (pk->spare && !pk->spare.heap ? pk->spare.allocatedSize : 0); }
    os_unfair_lock_unlock(&g_smu);
    for (int i = 0; i < g_ntreg; i++) { treg_t *r = &g_treg[i]; if (!r->ok || !r->t.serial || !nvn_hm_get(&gone_ser, &r->t.serial)) continue;
        treg_drop_views(r); r->evicted = 1; reg_bump(i, 0); pool_seen_clear(i); }
    for (uint32_t i = 0; i < gone_ser.cap; i++) if (gone_ser.vals[i]) { uint64_t ser; memcpy(&ser, gone_ser.keys + (size_t)i * 8, 8); vc_set *v = nvn_hm_del(&g_vc, &ser); if (v) { vc_pool_unlink(v); vc_set_free(v); } }
    os_unfair_lock_unlock(&g_rmu);
    free(gone_ser.keys); free(gone_ser.vals);
    atomic_fetch_add(&g_evict_n, n); atomic_fetch_add(&g_evict_bytes, bytes);
    if (n_out) *n_out = n;
    return bytes;
} }
// Small devices (Metal recommended working set under 6 GB: 8 GB iPhones, M1 iPads, 8 GB Macs) sweep idle uploaded textures every PKG_SWEEP_DS without waiting for OS memory pressure so
// an area's copies leave once the game has left it (docs/reference/memory.md). On larger devices, the same 10 s sweep runs while OS memory pressure remains at or above mp_act_level()
// (DISPATCH_SOURCE_TYPE_MEMORYPRESSURE notifies on state transitions, so textures that were still fresh during the initial load-time trim are evicted once they age past PKG_IDLE_DS
// without flushing recycled render-target heaps). DM_NVN_TEX_EVICT_IDLE=0 / 1 forces the non-pressure sweep off / on; DM_NVN_MEM_PRESSURE=0 disables pressure trims and sweeps.
static int g_sweep_on = -1;
static void pkg_sweep(void) {
    if (g_sweep_on < 0) {
        const char *e = getenv("DM_NVN_TEX_EVICT_IDLE"); g_sweep_on = e && *e ? atoi(e) > 0 : small_working_set(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0);
        if (g_sweep_on) MLOG("uploaded textures nothing used for %d s are freed every %d s, not only at memory pressure (%s)", PKG_IDLE_DS / 10, PKG_SWEEP_DS / 10, e && *e ? "DM_NVN_TEX_EVICT_IDLE" : "Metal's working set under 6 GB");
    }
    int mp_lv = mp_act_level();
    int mp_cur = atomic_load_explicit(&g_mp_cur, memory_order_relaxed);
    int bp = mp_lv ? res_budget_pressure(res_alloc_bytes_total(), g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0) : 0;
    int under_pressure = (mp_lv && mp_cur >= mp_lv) || bp >= 1;
    if ((!g_sweep_on && !under_pressure) || (g_sweep_last && g_tu_now >= g_sweep_last && g_tu_now - g_sweep_last < PKG_SWEEP_DS)) return;
    g_sweep_last = g_tu_now;
    uint32_t idle_ds = ((mp_lv && mp_cur >= 2) || bp >= 3) ? PKG_IDLE_CRIT_DS : PKG_IDLE_DS;
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW); unsigned n = 0; uint64_t b = pkg_evict_idle(idle_ds, &n);
    if (!n) return;
    if (!g_sweep_on) {
        atomic_fetch_add(&g_mp_trims, 1); atomic_fetch_add(&g_mp_freed, b);
        static int nlp; if (nlp++ < 8) MLOG("[mem] memory pressure sweep: idle uploaded textures freed: %u, %llu MB, %.1f ms (pressure freed %llu MB in all)", n, (unsigned long long)(b >> 20), (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1e6,
                                            (unsigned long long)(atomic_load(&g_mp_freed) >> 20));
        return;
    }
    atomic_fetch_add(&g_sweep_n, n); atomic_fetch_add(&g_sweep_bytes, b);
    static int nl; if (nl++ < 8) MLOG("[mem] idle uploaded textures freed: %u, %llu MB, %.1f ms (in all %llu, %llu MB)", n, (unsigned long long)(b >> 20), (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1e6,
                                     (unsigned long long)atomic_load(&g_sweep_n), (unsigned long long)(atomic_load(&g_sweep_bytes) >> 20));
}
// A dynamic TXQ reads the guest descriptor. It can query a view before any Metal texture
// was made, and the view's dimensions are independent of residency and host render scale.
static void tex_query_row(const treg_t *r, uint32_t row[DMSH_TEX_QUERY_WORDS]) {
    if (!r->ok || r->gone) return;
    const nvn_texdesc *d = &r->t.d;
    const view_t *v = r->has_v ? &r->v : NULL;
    unsigned l0 = v && v->set_levels ? v->base_level : 0;
    if (l0 >= d->levels) return;
    unsigned nl = v && v->set_levels && v->nlevels ? MIN(v->nlevels, d->levels - l0) : d->levels - l0;
    unsigned shift = MIN(l0, 31u);
    unsigned w = MAX(d->width >> shift, 1u), h = MAX(d->height >> shift, 1u), z = 1;
    unsigned mip = 3;
    int target = tex_reg_target(r);
    if (target == NVN_TEXTURE_TARGET_3D) { z = MAX(d->depth >> shift, 1u); mip = 7; }
    if (target == NVN_TEXTURE_TARGET_1D || target == NVN_TEXTURE_TARGET_BUFFER) { h = 1; mip = 1; }
    if (target == NVN_TEXTURE_TARGET_1D_ARRAY || target == NVN_TEXTURE_TARGET_2D_ARRAY ||
        target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY || target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY) {
        unsigned layers = MAX(r->t.L.layers, 1u);
        unsigned first = v && v->set_layers ? v->min_layer : 0;
        unsigned count = v && v->set_layers ? v->nlayers : 0;
        unsigned unit = target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY ? 6 : 1;
        if (unit == 6 && count % 6) { first *= 6; count *= 6; }  // cube views can specify cubes
        if (first >= layers) return;
        layers = (count ? MIN(count, layers - first) : layers - first) / unit;
        if (!layers) return;
        if (target == NVN_TEXTURE_TARGET_1D_ARRAY) { h = layers; mip = 1; } else z = layers;
    }
    row[0] = w; row[1] = h; row[2] = z;
    row[3] = nl; row[4] = d->samples > 1 ? gpu_samples((uint32_t)d->samples) : 1u; row[5] = mip;
}

static inline int pool_table_len(int need, int cap);
// Caller holds g_rmu. A different pool or registration generation gets its own snapshot so
// commands already encoded keep the descriptor metadata they were bound with.
// Sized in chunks (pool_table_len), patched incrementally via REG_LOG, and backed by its own small spare ring
// so large query tables do not churn or evict pool_walk spares.
static id<MTLBuffer> tex_query_table(int base) {
    static id<MTLBuffer> table;
    static uint64_t generation;
    static int table_base;
    static struct { __strong id<MTLBuffer> buf; uint64_t fence; } spares[2];
    uint64_t gen = atomic_load(&g_reg_gen);
    if (table && gen == generation && base == table_base) return table;
    unsigned n = (unsigned)pool_table_len(g_ntreg - base, 1 << 20);
    size_t bytes = sizeof(uint32_t) * (1 + (size_t)(n + 1) * DMSH_TEX_QUERY_WORDS);
    size_t alloc_len = (bytes + 0xffff) & ~(size_t)0xffff;
    #define TQ_TAKE() ({ \
        id<MTLBuffer> _b = nil; uint64_t _done = g_done; \
        for (int _i = 0; _i < 2; _i++) if (spares[_i].buf && spares[_i].fence <= _done && spares[_i].buf.length == alloc_len) { _b = spares[_i].buf; spares[_i].buf = nil; break; } \
        if (!_b) { _b = [g_dev newBufferWithLength:alloc_len options:MTLResourceStorageModeShared]; if (_b) res_add(_b); } \
        _b; \
    })
    #define TQ_GIVE(OLD) do { \
        id<MTLBuffer> _old = (OLD); \
        if (_old) { \
            if (_old.length != alloc_len) { defer_obj_release(_old); } \
            else { \
                int _s = -1; \
                for (int _i = 0; _i < 2; _i++) if (!spares[_i].buf) { _s = _i; break; } \
                if (_s < 0) _s = spares[0].fence <= spares[1].fence ? 0 : 1; \
                if (spares[_s].buf) defer_obj_release(spares[_s].buf); \
                spares[_s].buf = _old; spares[_s].fence = g_fence + 1; \
            } \
        } \
    } while (0)
    if (table && base == table_base && *(const uint32_t *)table.contents == n && gen - generation < REG_LOG) {
        static int *ids; static size_t idcap; size_t nid = 0; int known = 1;
        for (uint64_t g = generation + 1; g <= gen && known; g++) {
            int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
            if (!known || nsamp == REG_POOL) { known = 0; break; }
            if (nsamp == 0) {
                if (nid == idcap) { idcap = idcap ? idcap * 2 : 64; ids = realloc_or_die(ids, idcap * sizeof *ids, "the texture query patch"); }
                ids[nid++] = nid_;
            }
        }
        if (known) {
            const uint32_t *old_w = (const uint32_t *)table.contents;
            id<MTLBuffer> next = nil; uint32_t *new_w = NULL;
            for (size_t k = 0; k < nid; k++) {
                int i = ids[k] - base;
                if (i < 0 || (unsigned)i >= n) continue;
                uint32_t row[DMSH_TEX_QUERY_WORDS] = {0};
                tex_query_row(&g_treg[ids[k]], row);
                const uint32_t *cur = (new_w ? new_w : old_w) + 1 + (size_t)i * DMSH_TEX_QUERY_WORDS;
                if (!memcmp(cur, row, sizeof row)) continue;
                if (!next) {
                    next = TQ_TAKE();
                    if (!next) MDIE("cannot allocate %zu bytes for texture query metadata", bytes);
                    new_w = next.contents;
                    memcpy(new_w, old_w, bytes);
                }
                memcpy(new_w + 1 + (size_t)i * DMSH_TEX_QUERY_WORDS, row, sizeof row);
            }
            generation = gen;
            if (!next) return table;
            TQ_GIVE(table);
            table = next;
            return table;
        }
    }
    id<MTLBuffer> next = TQ_TAKE();
    if (!next) MDIE("cannot allocate %zu bytes for texture query metadata", bytes);
    uint32_t *words = next.contents;
    memset(words, 0, bytes);
    words[0] = n;
    for (unsigned i = 0; i < n && base + (int)i < g_ntreg; i++) tex_query_row(&g_treg[base + (int)i], words + 1 + (size_t)i * DMSH_TEX_QUERY_WORDS);
    TQ_GIVE(table);
    table = next; generation = gen; table_base = base;
    #undef TQ_TAKE
    #undef TQ_GIVE
    return table;
}

static uint64_t pool_walk(int samp, int dtt, int dpf, int base, __unsafe_unretained id<MTLBuffer> *out);
static uint64_t pool_gpu(int samp, int dtt, int dpf, int base, __unsafe_unretained id<MTLBuffer> *out) {   // what it resolves is not a use (g_pool_walk)
    g_pool_walk = 1; uint64_t r = pool_walk(samp, dtt, dpf, base, out); g_pool_walk = 0; return r;
}
static inline int pool_table_len(int need, int cap) {
    if (need < 1) need = 1;
    // Grow large bindless pool tables in chunks (4K up to 64K IDs, 64K above) so streaming texture registrations
    // keep the table's length constant and take incremental patches instead of full rebuilds and residency-set churn.
    int step = need <= 4096 ? 1 : need <= 65536 ? 4096 : 65536;
    int rounded = (need + step - 1) & ~(step - 1);
    if (cap > 0 && rounded > cap) rounded = cap;
    return rounded < need ? need : rounded;
}
static uint64_t pool_walk(int samp, int dtt, int dpf, int base, __unsafe_unretained id<MTLBuffer> *out) {
    pool_seen_scan();
    if (!samp) (void)treg_ep();   // sync pending serial notes so pool_entry's !r->view guards see views dropped by ghost eviction / takeover in this submission
    uint64_t rg = atomic_load(&g_reg_gen), sg = samp ? 0 : atomic_load(&g_ser_gen), sg_live = samp ? 0 : atomic_load(&g_ser_live_gen);   // a sampler table follows registrations alone
    uint64_t need_rg = g_sub_reg_gen ? g_sub_reg_gen : rg;
    uint64_t need_sg = (samp || !g_sub_ser_gen) ? sg : g_sub_ser_gen;
    pool_snap *p = NULL, *free_ = NULL;
    for (int i = 0; i < POOL_SNAPS && !p; i++) { pool_snap *q = &g_psnap[i];
        if (!q->buf) { if (!free_) free_ = q; }
        else if (q->samp == samp && q->dtt == dtt && q->dpf == dpf && q->base == base) p = q; }
    int sub_stale = p && p->sub && p->sub != g_sub_serial;   // its unowned retired views went at submission end
    int trans_reset = p && p->trans_gen && p->trans_gen != g_treg_trans_gen;   // a serial-epoch reset dropped owner-held retired views
    int stale = sub_stale || trans_reset;
    int walk_on = p && p->left && p->frame != atomic_load(&g_cur_frame) && (p->left_req || !pool_budget_full() || (!p->over && stand_on()));   // left: the walk goes on next frame, unless the budget has no room and nothing read waits: another walk would build the same table (but one, when the budget has filled since the last: what that left out for a later walk gets its stand-in)
    if (p && p->reg >= need_rg && p->ser >= need_sg && p->ser_live == sg_live && !stale && !walk_on) { p->sync_sub = g_sub_serial; p->handed_out = 1; *out = p->buf; return p->gpu; }
    // Only registrations and noted storage changes since the table was built (each generation in its log), the IDs without storage after a pool change and the transient IDs in a
    // new submission: take those IDs again, by the walk's rules and within what this frame may still make. The table is kept when none of them changes an entry; otherwise the old
    // one is copied and patched, as draws already encoded read the old one. A sparse mapping comes as notes of the textures it changes (treg_sparse_notes). Ocarina of Time,
    // a seven-minute walk through Kokiri Forest: building the tables whole took about 53 s (61,000 builds)
    int pool_cap = samp ? (g_spool_n > base ? g_spool_n - base : 0) : (g_tpool_n > base ? MIN(g_tpool_n - base, (int)(POOL_SEEN_WORDS * 32) - 1 - base) : (int)(POOL_SEEN_WORDS * 32) - 1 - base);
    int nn = pool_table_len((samp ? g_nsreg : g_ntreg) - base, pool_cap);
    if (p && !walk_on && !trans_reset) do {
        if (rg - p->reg >= REG_LOG || sg - p->ser >= SER_LOG) { g_stat_pool_nopatch[0]++; break; }
        if (*(const uint32_t *)p->buf.contents != (uint32_t)nn) { g_stat_pool_nopatch[2]++; break; }
        static int *ids; static size_t idcap; size_t nid = 0; int known = 1, pools = 0;
        ids_begin(5);
        #define POOL_ID(x) do { int _id = (x), _i = _id - base; if (_i >= 0 && _i < nn && !(samp && !_i)) { \
            if (_id >= g_pids[5].cap) { int _c = _id + 4096; g_pids[5].stamp = realloc_or_die(g_pids[5].stamp, (size_t)_c * sizeof *g_pids[5].stamp, "the pool tables' ID lists"); \
                memset(g_pids[5].stamp + g_pids[5].cap, 0, (size_t)(_c - g_pids[5].cap) * sizeof *g_pids[5].stamp); g_pids[5].cap = _c; } \
            if (g_pids[5].stamp[_id] != g_pids[5].cur) { g_pids[5].stamp[_id] = g_pids[5].cur; \
                if (nid == idcap) { idcap = idcap ? idcap * 2 : 256; ids = realloc_or_die(ids, idcap * sizeof *ids, "the pool table patch"); } ids[nid++] = _id; } } } while (0)
        for (uint64_t g = p->reg + 1; g <= rg && known; g++) {
            int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
            if (!known) break;
            if (nsamp == REG_POOL) pools = !samp;
            else if (nsamp == (samp != 0)) POOL_ID(nid_);
        }
        if (known && p->ser != sg) {
            for (uint64_t g = p->ser + 1; g <= sg && known; g++) {
                uint64_t serial = 0; known = own_note_at(g, &serial);
                if (known && serial) for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &serial); k && nid < POOL_IDS_MAX; k = g_treg[k - 1].next) POOL_ID(k - 1);
            }
        }
        if (known && pools) {   // a memory pool came or went: the IDs found without storage may have it now (the IDs of a pool Finalize removed were noted, treg_gone)
            if (p->dead.n < 0) { g_stat_pool_nopatch[1]++; break; }
            for (int k = 0; k < p->dead.n; k++) POOL_ID(p->dead.v[k]);
        }
        if (known && sub_stale) {   // a new submission: the unowned retired views the table holds went at the end of the last one
            if (p->trans.n < 0) { g_stat_pool_nopatch[4]++; break; }
            for (int k = 0; k < p->trans.n; k++) POOL_ID(p->trans.v[k]);
        }
        #undef POOL_ID
        if (!known) { g_stat_pool_nopatch[3]++; break; }
        if (nid >= POOL_IDS_MAX) { g_stat_pool_nopatch[0]++; break; }
        int is_tbuf = !samp && dtt == MTLTextureTypeTextureBuffer;
        size_t lead_off = DMSH_POOL_HEAD + 8 * (size_t)(nn + 1);
        uint64_t *e = (uint64_t *)((uint8_t *)p->buf.contents + DMSH_POOL_HEAD), dummy = e[nn], room = samp ? UINT64_MAX : pool_room(), spent = g_walk_spent;
        const uint32_t *old_leads = is_tbuf ? (const uint32_t *)(const void *)((const uint8_t *)p->buf.contents + lead_off) : NULL;
        int gone = 0, left = 0, left_req = 0, alloc_failed = 0; id<MTLBuffer> b = nil; uint64_t *be = NULL, lpos = 0; uint32_t *bleads = NULL;   // lpos: the log position the old buffer holds, where this patch's entries begin
        // Owner-held retired views (t == 2) stay valid across submissions and invalidate via REG_LOG / SER_LOG / own_epoch (guarded by trans_gen),
        // so p->trans tracks only submission-transient unowned views (t == 1) and p->dead is kept untouched when !pools and no new dead ID appears.
        pool_ids nd = {0}, nt = {0};
        int dead_kept = !pools, trans_kept = !sub_stale && p->trans.n == 0;
        if (!dead_kept) ids_begin(0);
        if (!trans_kept) {
            ids_begin(1);
            if (!sub_stale) {
                if (p->trans.n < 0) nt.n = -1;
                else for (int k = 0; k < p->trans.n; k++) { int id_ = p->trans.v[k]; if (id_ >= 0 && id_ < g_ntreg && g_treg[id_].ok && !g_treg[id_].gone && g_treg[id_].retired && g_treg[id_].view && g_treg[id_].transient_sub == g_sub_serial) ids_add(1, &nt, id_); }
            }
        }
        int has_ret_trans = p->trans_gen != 0;
        for (size_t k = 0; k < nid; k++) {
            int i = ids[k] - base; if (i < 0 || i >= nn || (samp && !i)) continue;
            uint64_t used = g_walk_spent - spent, limit = used < room ? room - used : 0;   // what this patch made comes off the room
            int d = 0, t = 0; uint32_t lead = 0xffffffffu;
            uint64_t r = pool_entry(samp, dtt, dpf, ids[k], limit, &gone, &left, &left_req, &t, &d, is_tbuf ? &lead : NULL);
            if (!r) lead = 0xffffffffu;
            r = r ? r : dummy;
            if (d) {
                if (dead_kept) { ids_begin(0); ids_keep(0, &nd, &p->dead); dead_kept = 0; }
                ids_add(0, &nd, ids[k]);
            }
            if (t == 1) {
                if (trans_kept) { ids_begin(1); trans_kept = 0; }
                ids_add(1, &nt, ids[k]);
            }
            if (t) has_ret_trans = 1;
            int chg = (r != (be ? be[i] : e[i])) || (is_tbuf && lead != (bleads ? bleads[i] : old_leads[i]));
            if (!chg) continue;
            if (!b) {
                if (!p->handed_out) {
                    b = p->buf;
                    be = e;
                    bleads = is_tbuf ? (uint32_t *)(void *)((uint8_t *)p->buf.contents + lead_off) : NULL;
                } else {
                    b = pool_patch_take(p);
                    if (!b) { alloc_failed = 1; g_stat_pool_nopatch[5]++; break; }
                    be = (uint64_t *)((uint8_t *)b.contents + DMSH_POOL_HEAD);
                    bleads = is_tbuf ? (uint32_t *)(void *)((uint8_t *)b.contents + lead_off) : NULL;
                    lpos = g_plog[p - g_psnap].n;
                }
            }
            be[i] = r;
            if (bleads) bleads[i] = lead;
            plog_add_lead(p, (uint32_t)i, r, lead);
        }
        if (alloc_failed) { free(nd.v); free(nt.v); break; }   // leave the snapshot and its lists untouched for the rebuild path below
        g_stat_pool_pchg += pools; g_stat_pool_schg += sub_stale;
        if (!dead_kept) { free(p->dead.v); p->dead = nd; }
        if (!trans_kept) { free(p->trans.v); p->trans = nt; }
        p->reg = rg; p->ser = sg; p->ser_live = sg_live; p->sub = p->trans.n ? g_sub_serial : 0; p->trans_gen = has_ret_trans ? g_treg_trans_gen : 0; p->sync_sub = g_sub_serial;
        if (left) { p->left += left; p->left_req += left_req; p->frame = atomic_load(&g_cur_frame); }   // textures past this frame's room: the walk goes on next frame, as for its own
        if (!b) { g_stat_pool_kept++; p->handed_out = 1; *out = p->buf; return p->gpu; }
        if (b != p->buf) { pool_table_give(p->buf, (int)(p - g_psnap), lpos); p->buf = b; p->gpu = b.gpuAddress; }
        p->handed_out = 1;
        g_psnap_gen++; g_tex_snap_gen++; g_stat_pool_patched++;
        *out = b; return p->gpu;
    } while (0);
    // A change the patch cannot take starts another walk. Small pools pay little (Mario Party Superstars: 0.1 ms), but Ocarina of Time registers something between most of its draws in a pool of
    // 33,024 IDs: 8 walks a frame, a quarter of the replay, each with a new buffer and a residency commit. So past POOL_SUB_MS of walks a submission the table stands until the next submission,
    // provided it was already validated in this submission (so anything retired since waits behind this submission's fence) or nothing has changed since it was built. A table from an earlier
    // submission with unapplied changes does not stand: textures or views retired in earlier submissions may already have left the residency set.
    if (g_walk_sub != g_sub_serial) { g_walk_sub = g_sub_serial; g_walk_ms = 0; }
    if (p && p->buf && (samp || dtt != MTLTextureTypeTextureBuffer) && g_walk_ms >= POOL_SUB_MS && !stale && (p->sync_sub == g_sub_serial || (p->reg == rg && p->ser == sg && p->ser_live == sg_live))) { p->sync_sub = g_sub_serial; p->handed_out = 1; *out = p->buf; return p->gpu; }
    pool_snap *was = p;
    uint64_t t0 = mach_absolute_time();
    int n = pool_table_len((samp ? g_nsreg : g_ntreg) - base, pool_cap);
    size_t metadata = !samp && dtt == MTLTextureTypeTextureBuffer ? 4 * (size_t)(n + 1) : 0;
    id<MTLBuffer> b = pool_table_take(DMSH_POOL_HEAD + 8 * (size_t)(n + 1) + metadata);
    if (!b) {
        RED_ONCE(186, "no memory for a pool table of %d IDs at base %d (%s): keeping a resident table or the dummy", n, base, samp ? "samplers" : "textures");
        if (was && was->buf && !stale && (was->sync_sub == g_sub_serial || (was->reg == rg && was->ser == sg))) { *out = was->buf; return was->gpu; }
        return pool_fallback_table(samp, 0, dtt, dpf, 0, out);
    }
    g_stat_pool_why[!was ? 0 : was->ser != sg ? 2 : was->reg != rg ? 1 : stale ? 3 : 4]++;
    if (!p) p = free_ ? free_ : &g_psnap[g_psnap_next++ % POOL_SNAPS];
    uint8_t *c = b.contents; *(uint32_t *)c = (uint32_t)n;
    if (!samp) { uint64_t seen = pool_seen_gpu_t(dtt); *(uint64_t *)(c + 8) = seen ? seen + (unsigned)base / 8 : 0; }   // a shader marks an ID of the pool, the bitmap has host IDs: it starts at the pool's base, a multiple of 256 (dpool_init)
    uint32_t *leads = metadata ? (uint32_t *)(void *)(c + DMSH_POOL_HEAD + 8 * (size_t)(n + 1)) : NULL;
    *(uint32_t *)(void *)(c + DMSH_POOL_BIAS) = leads ? (uint32_t)((uint8_t *)leads - c) : 0;
    if (leads) memset(leads, 0xff, metadata);
    uint64_t *e = (uint64_t *)(c + DMSH_POOL_HEAD);
    uint64_t dummy = samp ? dummy_samp_rid() : dtt == MTLTextureTypeTextureBuffer ?
        (dummy_tbuf(dpf) ? g_dummy_tbuf_rid[dpf & 3] : 0) : (dummy_tex(dtt, dpf) ? g_dummy_tex_rid[dtt % DMY_NT][dpf & 3] : 0);
    int real = 0, gone = 0, left = 0, left_req = 0; uint64_t limit = samp ? UINT64_MAX : pool_walk_limit(base, n);
    pool_ids nd = {0}, nt = {0}; ids_begin(0); ids_begin(1);
    int has_ret_trans = 0;
    if (samp) { e[0] = samp_pool_zero() ? g_samp_zero_rid : dummy; real += e[0] != dummy; }
    for (int i = samp ? 1 : 0; i < n; i++) {
        int d = 0, t = 0; uint64_t r = pool_entry(samp, dtt, dpf, base + i, limit, &gone, &left, &left_req, &t, &d, leads ? leads + i : NULL);
        if (d) ids_add(0, &nd, base + i);
        if (t == 1) ids_add(1, &nt, base + i);
        if (t) has_ret_trans = 1;
        e[i] = r ? r : dummy; real += r != 0 && r != dummy;
    }
    e[n] = dummy;
    pool_table_give(p->buf, -1, 0); free(p->dead.v); free(p->trans.v); plog_build(p, n, metadata != 0);   // the spares of the table's earlier build, or of another table in this slot, are of no live table now
    // Unowned retired views drop at submission end (sub / trans); owner-held retired views stay valid until ghost/takeover note (own_note -> ser_sync) or a serial-epoch reset (trans_gen)
    *p = (pool_snap){b, b.gpuAddress, rg, sg, sg_live, atomic_load(&g_cur_frame), nt.n ? g_sub_serial : 0, has_ret_trans ? g_treg_trans_gen : 0, g_sub_serial, samp, dtt, dpf, base, left, left_req, nd, nt, samp || g_walk_over, 1};
    g_psnap_gen++; g_tex_snap_gen++;
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    double ms = (double)(mach_absolute_time() - t0) * tb.numer / tb.denom / 1e6; g_stat_pool_ms += ms;
    if (!samp) g_walk_ms += ms;
    if (!samp && g_stat_pool_builds % 500 == 0) {   // how the walk stands: textures registered, read by a shader, left out; and what those read come to
        unsigned nseen = 0; uint64_t bseen = 0; for (int i = 0; i < n; i++) { int id_ = base + i; if (id_ >= 0 && id_ < g_ntreg && g_treg[id_].ok && pool_seen(id_)) { nseen++; bseen += pool_tex_size(&g_treg[id_].t); } }
        // What the pools wire, and how much of that is texture storage, which the GPU reads only through the Metal textures: the duplicate
        uint64_t pres = 0, pall = 0, tres = 0, tall = 0; typedef struct { uint64_t lo, hi; } rng; rng *rs = malloc(sizeof *rs * (size_t)n); int nr = 0;
        for (int i = 0; i < n && rs; i++) { int id_ = base + i; if (id_ >= 0 && id_ < g_ntreg && g_treg[id_].ok && !g_treg[id_].gone && g_treg[id_].t.mem) { rs[nr].lo = (uint64_t)(uintptr_t)g_treg[id_].t.mem; rs[nr].hi = rs[nr].lo + pool_tex_size(&g_treg[id_].t); nr++; } }
        if (rs) { qsort(rs, (size_t)nr, sizeof *rs, pool_size_cmp); os_unfair_lock_lock(&g_mu);
            for (int k = 0; k < g_npool; k++) { uint64_t sz = g_pools[k].hi - g_pools[k].lo; pall += sz; if (g_pools[k].res) pres += sz; }
            uint64_t end = 0; for (int i = 0; i < nr; i++) { uint64_t lo = MAX(rs[i].lo, end), hi = rs[i].hi; if (hi <= lo) continue; end = hi; tall += hi - lo; int q = pool_peek(lo); if (q >= 0 && g_pools[q].res) tres += hi - lo; }
            os_unfair_lock_unlock(&g_mu); free(rs); }
        MLOG("pool walk: tables made %llu, reused %llu; passes ended after a pool shader that may read depth %llu", (unsigned long long)g_pool_made, (unsigned long long)g_pool_reused, (unsigned long long)g_fb_split_pool);
        MLOG("pool walk: %d IDs, %d left out, %u read by a shader (%llu MB), allocated %llu MB; memory pools %llu MB, wired %llu MB; texture storage %llu MB, in wired pools %llu MB", n, left, nseen, (unsigned long long)(bseen >> 20), (unsigned long long)(g_dev.currentAllocatedSize >> 20), (unsigned long long)(pall >> 20), (unsigned long long)(pres >> 20), (unsigned long long)(tall >> 20), (unsigned long long)(tres >> 20)); }
    static int gone_logged; int log_gone = gone && !gone_logged++;
    if (g_stat_pool_builds++ < 16 || g_stat_pool_builds % 1000 == 0 || log_gone)
        MLOG("pool for handles traced to no slot: %s pool (texture type %d, class %d) at base %d, %d IDs of which %d hold %s and %d have no storage (memory pool finalized or gone), built in %.2f ms (%llu builds, %.0f ms in all; "
             "built because new %llu, registration %llu, storage %llu, retired IDs %llu, textures left out %llu; taken alone: %llu tables patched, %llu kept (%llu over memory pool changes, %llu over a new submission); "
             "not: too many %llu, a pool change over too many IDs without storage %llu, a new submission over too many retired IDs %llu, resized %llu, a change without a note %llu, no table %llu)", samp ? "sampler" : "texture",
             samp ? -1 : dtt, samp ? -1 : dpf, base, n, real, samp ? "samplers" : "textures of the type", gone, ms, (unsigned long long)g_stat_pool_builds, g_stat_pool_ms,
             (unsigned long long)g_stat_pool_why[0], (unsigned long long)g_stat_pool_why[1], (unsigned long long)g_stat_pool_why[2], (unsigned long long)g_stat_pool_why[3], (unsigned long long)g_stat_pool_why[4],
             (unsigned long long)g_stat_pool_patched, (unsigned long long)g_stat_pool_kept, (unsigned long long)g_stat_pool_pchg, (unsigned long long)g_stat_pool_schg,
             (unsigned long long)g_stat_pool_nopatch[0], (unsigned long long)g_stat_pool_nopatch[1], (unsigned long long)g_stat_pool_nopatch[4], (unsigned long long)g_stat_pool_nopatch[2], (unsigned long long)g_stat_pool_nopatch[3], (unsigned long long)g_stat_pool_nopatch[5]);
    *out = b; return p->gpu;
}
static void pool_snap_res_check(void) {   // caller holds g_rmu; DM_RES_CHECK=1: verify live up-to-date pool tables hold no stale/gone resource IDs
    uint64_t rg = atomic_load(&g_reg_gen), sg = atomic_load(&g_ser_gen);
    for (int k = 0; k < POOL_SNAPS; k++) {
        const pool_snap *q = &g_psnap[k];
        if (!q->buf || q->samp || q->sync_sub != g_sub_serial || q->reg != rg || q->ser != sg) continue;
        int stale = (q->sub && q->sub != g_sub_serial) || (q->trans_gen && q->trans_gen != g_treg_trans_gen);
        if (stale) continue;
        uint32_t n = *(const uint32_t *)q->buf.contents;
        const uint64_t *e = (const uint64_t *)((const uint8_t *)q->buf.contents + DMSH_POOL_HEAD);
        uint64_t dmy = e[n];
        for (uint32_t i = 0; i < n; i++) {
            uint64_t rid = e[i];
            if (!rid || rid == dmy) continue;
            int tid = q->base + (int)i;
            id matched = nil;
            const treg_t *r = tid >= 0 && tid < g_ntreg ? &g_treg[tid] : NULL;
            if (r && r->ok && !r->gone) {
                if (r->view && r->view_rid == rid) matched = (__bridge id)r->view;
                else if (r->stand && r->stand_rid == rid) matched = (__bridge id)r->stand;
                else for (unsigned j = 0; j < sizeof r->palt / sizeof r->palt[0]; j++)
                    if (r->palt[j] && r->palt_rid[j] == rid) { matched = (__bridge id)r->palt[j]; break; }
            }
            if (matched) { res_check(matched, "pool_snap", tid); continue; }
            if (g_res_missing < 40) {
                g_res_missing++;
                MLOG("[RED] missing residency #%d: pool_snap(%d,%d) slot %d stale resource ID %#llx (ok=%d gone=%d retired=%d view=%p stand=%p)",
                     g_res_missing, q->dtt, q->dpf, tid, (unsigned long long)rid,
                     r ? r->ok : 0, r ? r->gone : 0, r ? r->retired : 0,
                     r ? r->view : NULL, r ? r->stand : NULL);
            }
        }
    }
}
// Once a second, when a submission begins: the shared render targets another one drew over and that have not been used since go (nvn_owner.m, own_alias_dead_locked). Unused for
// TU_IDLE, a target the game still reads every frame stays. Their texture IDs drop their views, so a pool walk gives them the dummy until a pass writes the texture again
// (pool_unwritten_target), as for a target never written, rather than making it again; a binding or a write makes it again (tex_mtl_), filled as a new texture is. TU_MAX a pass at
// most: each serial that goes is a note, and past SER_LOG of them every texture ID takes the slow path once
enum { TU_IDLE = 30, TU_MAX = 256 };   // deciseconds; textures a pass
static uint32_t g_tu_last;   // g_tu_now at the last pass
static uint64_t g_tu_n, g_tu_bytes, g_tu_serials, g_tu_pinned, g_tu_ns, g_tu_passes;
static uint64_t g_stat_ipool_builds, g_stat_ipool_patched, g_stat_ipool_kept;
static int tu_use_of(id o, own_use *u) {   // own_use_fn; the pass's mark keeps the record (the sweep below)
    uintptr_t k = (uintptr_t)(__bridge void *)o;
    os_unfair_lock_lock(&g_tu_lk); tu_rec *r = nvn_hm_get(&g_tu, &k); if (r) { r->pass = g_tu_pass_no; *u = r->stamp; } os_unfair_lock_unlock(&g_tu_lk);
    // When bindless image pools are active (e.g. Switch 2 Ounce implicit writable images), img_pool_elem eagerly rematerializes
    // live ShaderWrite textures on the next frame; evicting them while still held by a live serial causes an infinite 3 s churn loop.
    if (r && !u->unheld_only && g_stat_ipool_builds && [o respondsToSelector:@selector(usage)] && (((id<MTLTexture>)o).usage & MTLTextureUsageShaderWrite))
        u->unheld_only = 1;
    return r != NULL;
}
static own_dead_stats tu_pass_ex(uint32_t idle_ds, uint32_t max_evict, uint32_t alias_idle) {
    own_dead_stats st = {0};
    @autoreleasepool {
        uint64_t t0 = bp_now(); uint32_t now = g_tu_now, since = g_tu_last <= now ? g_tu_last : 0; g_tu_last = now;
        os_unfair_lock_lock(&g_tu_lk); g_tu_pass_no++; os_unfair_lock_unlock(&g_tu_lk);
        // The reads by texture ID since the last pass: those the shaders marked in a pool (the marks pool_seen_scan has folded into g_seen_done go from the bitmap, so the next pass
        // sees only new ones; the others it folds first) and the bindings (tex_fast_rid), onto their textures' records
        os_unfair_lock_lock(&g_rmu);
        seen_stamp_used(now, 1);
        if (g_tu.n) {
            os_unfair_lock_lock(&g_tu_lk);
            for (int i = 0; i < g_ntreg; i++) { const treg_t *r = &g_treg[i];
                if (!r->ok || !r->view || r->used < since) continue;
                tu_rec *rec = tu_find((__bridge id)r->view); if (rec && rec->stamp.use < r->used) rec->stamp.use = r->used; }
            os_unfair_lock_unlock(&g_tu_lk);
        }
        os_unfair_lock_unlock(&g_rmu);
        if (!g_tu.n && !own_alias_buf_any()) return st;
        uint64_t *sers = NULL; uint32_t nser = 0;
        os_unfair_lock_lock(&g_smu);
        uint32_t buf_idle_f = max_evict == UINT32_MAX ? alias_idle : ALIAS_BUF_IDLE;
        uint32_t buf_idle_s = max_evict == UINT32_MAX ? ALIAS_IDLE_SUBS : ALIAS_BUF_IDLE_SUBS;
        uint32_t buf_max = max_evict == UINT32_MAX ? UINT32_MAX : ALIAS_BUF_TRIM;
        own_alias_trim_buf_locked(buf_idle_f, buf_idle_s, buf_max);
        if (g_tu.n) st = own_alias_dead_locked(now, idle_ds, alias_idle, tu_use_of, max_evict, &sers, &nser);
        os_unfair_lock_unlock(&g_smu);
        if (!g_tu.n) return st;
        if (nser) {
            os_unfair_lock_lock(&g_rmu);
            for (uint32_t i = 0; i < nser; i++) {
                for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &sers[i]); k; k = g_treg[k - 1].next) {
                    treg_t *tr = &g_treg[k - 1];
                    treg_drop_views(tr);
                    tr->evicted = 1;
                    pool_seen_clear(k - 1);
                }
            }
            os_unfair_lock_unlock(&g_rmu);
        }
        // The records of textures that left the sharing table (no mark from this pass) go; the released serials are kept to count those made again
        os_unfair_lock_lock(&g_tu_lk);
        if (g_tu_gone.n > 65536) nvn_hm_clear(&g_tu_gone, NULL);
        for (uint32_t i = 0; i < nser; i++) nvn_hm_put(&g_tu_gone, &sers[i], (void *)1);
        uintptr_t *ks = NULL; uint32_t nk = 0;
        for (uint32_t i = 0; i < g_tu.cap; i++) { tu_rec *r = g_tu.vals[i]; if (!r || r->pass == g_tu_pass_no) continue;
            if (!(nk & (nk + 1))) { uintptr_t *n = realloc(ks, (nk * 2 + 2) * sizeof *ks); if (!n) break; ks = n; }
            memcpy(&ks[nk++], g_tu.keys + (size_t)i * g_tu.klen, sizeof *ks); }
        for (uint32_t i = 0; i < nk; i++) free(nvn_hm_del(&g_tu, &ks[i]));   // collected first: a removal shifts entries
        uint32_t live = g_tu.n; uint64_t remade = g_tu_remade;
        os_unfair_lock_unlock(&g_tu_lk);
        free(ks); free(sers);
        g_tu_n += st.n; g_tu_bytes += st.bytes; g_tu_serials += st.serials; g_tu_pinned += st.pinned; g_tu_ns += bp_now() - t0; g_tu_passes++;
        static uint64_t at, was; uint64_t f = atomic_load(&g_cur_frame);
        if (f >= at + 300 && g_tu_n != was) { at = f; was = g_tu_n;
            MLOG("render targets drawn over and unused for %u s, released up to frame %llu: %llu textures, %llu MB (%llu serial entries with them; %llu kept by a pin), %llu made again; %u covered now; %llu passes, %.2f ms in all",
                 TU_IDLE / 10, (unsigned long long)f, (unsigned long long)g_tu_n, (unsigned long long)(g_tu_bytes >> 20), (unsigned long long)g_tu_serials, (unsigned long long)g_tu_pinned, (unsigned long long)remade, live,
                 (unsigned long long)g_tu_passes, g_tu_ns / 1e6); }
    }
    return st;
}
static void tu_pass(void) { (void)tu_pass_ex(TU_IDLE, TU_MAX, ALIAS_IDLE); }
static uint32_t g_nua_bdirty;
static uint32_t g_pm_probe_tu;   // g_tu_now of the last complete mark-ON frame whose GPU fence completed
enum { PM_PROBE_RING = 16 };
typedef struct { uint64_t fence, frame; uint32_t tu; } pm_probe_pend;
static pm_probe_pend g_pm_pend[PM_PROBE_RING];
static unsigned g_pm_pend_head, g_pm_pend_n;
static uint64_t g_pm_cur_frame, g_pm_cur_fence, g_pm_last_skip_frame;
static uint32_t g_pm_cur_tu;
static int g_pm_cur_open, g_pm_cur_on, g_pm_cur_skip, g_pm_sub_on;
static void pm_probe_drain(void) {
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    while (g_pm_pend_n && g_pm_pend[g_pm_pend_head].fence <= done) {
        pm_probe_pend p = g_pm_pend[g_pm_pend_head];
        if (p.tu > g_pm_probe_tu) g_pm_probe_tu = p.tu;
        // Once a complete mark-ON frame newer than the last skipped frame has finished on the GPU, shader read stamps are fresh again.
        if (g_pm_skipped_since_tu && p.frame > g_pm_last_skip_frame) g_pm_skipped_since_tu = 0;
        g_pm_pend_head = (g_pm_pend_head + 1) % PM_PROBE_RING;
        g_pm_pend_n--;
    }
}
static void pm_probe_push(uint64_t fence, uint64_t frame, uint32_t tu) {
    if (!fence || !tu) return;
    pm_probe_drain();
    if (g_pm_pend_n == PM_PROBE_RING) {
        g_pm_pend_head = (g_pm_pend_head + 1) % PM_PROBE_RING;
        g_pm_pend_n--;
    }
    g_pm_pend[(g_pm_pend_head + g_pm_pend_n) % PM_PROBE_RING] = (pm_probe_pend){fence, frame, tu};
    g_pm_pend_n++;
}
static void pm_probe_roll(uint64_t f) {
    if (g_pm_cur_open && f != g_pm_cur_frame) {
        if (g_pm_cur_on && !g_pm_cur_skip && g_pm_cur_fence)
            pm_probe_push(g_pm_cur_fence, g_pm_cur_frame, g_pm_cur_tu);
        g_pm_cur_open = 0; g_pm_cur_on = 0; g_pm_cur_skip = 0;
        g_pm_cur_fence = 0; g_pm_cur_tu = 0; g_pm_sub_on = 0;
    }
}
static void pm_probe_note(uint64_t f, int mark_on) {
    if (!g_cb) return;
    pm_probe_roll(f);
    if (!g_pm_cur_open) {
        g_pm_cur_open = 1;
        g_pm_cur_frame = f;
        g_pm_cur_tu = g_tu_now;
    }
    if (mark_on) { g_pm_cur_on = 1; g_pm_sub_on = 1; }
    else g_pm_cur_skip = 1;
}
static void pm_probe_commit(uint64_t fence) {
    if (g_pm_cur_open && g_pm_sub_on) {
        g_pm_cur_fence = fence;
        g_pm_sub_on = 0;
    }
    pm_probe_roll(atomic_load(&g_cur_frame));
}
static void pm_probe_sync(void) {
    pm_probe_roll(atomic_load(&g_cur_frame));
    pm_probe_drain();
}
static own_dead_stats tu_pass_pressure(int critical) {
    pm_probe_sync();
    uint32_t idle_ds = critical ? TU_IDLE_CRIT_DS : TU_IDLE_WARN_DS;
    uint32_t alias_idle = critical ? TU_ALIAS_IDLE_CRIT : ALIAS_IDLE;
    // If shader pool read marks were recently skipped, never cut below the time since the last completed mark-ON frame so live bindless targets are not evicted on stale stamps.
    if (g_pm_skipped_since_tu) {
        if (!g_pm_probe_tu || g_tu_now < g_pm_probe_tu) idle_ds = TU_IDLE;
        else {
            uint32_t floor_ds = (g_tu_now - g_pm_probe_tu) + 2;
            if (idle_ds < floor_ds) idle_ds = floor_ds;
        }
    }
    return tu_pass_ex(idle_ds, UINT32_MAX, alias_idle);
}
static int pool_mark_skip_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NVN_POOL_MARK_SKIP", 1); return m; }
static int pool_mark_off(void) {
    if (!sw_on(pool_mark_skip_mode()) || !g_seen_buf) return 0;
    uint64_t f = atomic_load(&g_cur_frame);
    int mark_on = 0;
    // Keep shader pool read marks live under residency-budget (>=75%) or OS memory pressure so mem_trim's short-idle dead-target eviction has exact per-frame stamps.
    if (mp_act_level() &&
        (atomic_load_explicit(&g_mp_cur, memory_order_relaxed) >= mp_act_level() ||
         res_budget_pressure(res_alloc_bytes_total(), g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0) >= 1))
        mark_on = 1;
    else if (f <= atomic_load_explicit(&g_pm_on_until, memory_order_relaxed))
        mark_on = 1;
    else if (g_pm_tu_probe_frame && f <= g_pm_tu_probe_frame)
        mark_on = 1;
    else {
        // Periodic 1-frame discovery probe every 30 frames (or every GHOST_IDLE / 2 frames while g_ghost > NGHOST so active retired bindless textures refresh before ghost_trim).
        uint64_t period = own_ghost_over_cap() ? (uint64_t)(GHOST_IDLE / 2) : 30u;
        if ((f % period) == 0) mark_on = 1;
    }
    if (!g_pso_pred) {
        if (mark_on) pm_probe_note(f, 1);
        else { pm_probe_note(f, 0); g_pm_skipped_since_tu = 1; g_pm_last_skip_frame = f; }
    }
    return !mark_on;
}
static int g_tu_manual;   // the tests keep the clock themselves and call tu_pass
static int tu_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NVN_RT_DEAD", 1); return m; }
static void tu_tick_step(void) {
    if (g_tu_now - g_tu_last >= 10) {
        if (g_pm_skipped_since_tu && !g_pm_tu_probe_frame && (!g_pm_probe_tu || g_tu_now - g_pm_probe_tu >= 15)) {
            // Run one complete frame with pool read marks enabled if no periodic/warm probe ran in the last 1.5 s (half of TU_IDLE).
            g_pm_tu_probe_frame = atomic_load(&g_cur_frame) + 1;
            g_pm_tu_probe_fence = 0;
            return;
        }
        if (g_pm_tu_probe_frame) {
            uint64_t f = atomic_load(&g_cur_frame);
            if (f <= g_pm_tu_probe_frame) return;
            if (!g_pm_tu_probe_fence) g_pm_tu_probe_fence = atomic_load(&g_fence);
            if (g_done < g_pm_tu_probe_fence) return;
            g_pm_tu_probe_frame = 0; g_pm_tu_probe_fence = 0; g_pm_skipped_since_tu = 0;
        }
        if (sw_on(tu_mode())) {
            int bp = mp_act_level() ? res_budget_pressure(res_alloc_bytes_total(), g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0) : 0;
            int os_mp = mp_act_level() ? atomic_load_explicit(&g_mp_cur, memory_order_relaxed) : 0;
            if (bp >= 1 || (mp_act_level() && os_mp >= mp_act_level()))
                (void)tu_pass_pressure(bp >= 3 || os_mp >= 2);
            else tu_pass();
        }
        else {
            g_tu_last = g_tu_now;
            os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
            if (own_alias_buf_any()) { os_unfair_lock_lock(&g_smu); own_alias_trim_buf_locked(ALIAS_BUF_IDLE, ALIAS_BUF_IDLE_SUBS, ALIAS_BUF_TRIM); os_unfair_lock_unlock(&g_smu); }
        }
    }
}
// Active-submission decisecond clock (1 unit = 100 ms, starting at 1): advances by elapsed monotonic time between submissions,
// capped at TU_TICK_MAX_NS (400 ms = 4 ds, below TU_IDLE_WARN_DS = 5 ds) per submission gap so pausing, unfocusing
// (oe focus state -> 2), or sleeping past PKG_IDLE_DS (30 s) does not jump g_tu_now ahead and make pkg_sweep() or tu_tick()
// evict the live scene's textures on the first resumed frame. OS memory pressure still triggers mem_trim() via g_mp_want.
static const uint64_t TU_TICK_MAX_NS = 400000000ull;
static uint64_t g_tu_last_ns, g_tu_active_ns;
static void tu_clock_advance(uint64_t now_ns) {
    if (g_tu_last_ns && now_ns > g_tu_last_ns) {
        uint64_t dt = now_ns - g_tu_last_ns;
        if (dt > TU_TICK_MAX_NS) dt = TU_TICK_MAX_NS;
        g_tu_active_ns += dt;
    }
    g_tu_last_ns = now_ns;
    g_tu_now = (uint32_t)(g_tu_active_ns / 100000000ull) + 1;
}
static void tu_clock_tick(void) {
    if (g_tu_manual) return;
    tu_clock_advance(clock_gettime_nsec_np(CLOCK_UPTIME_RAW));
}
static void tu_tick(void) {   // when a submission begins; DM_NVN_RT_DEAD=0 keeps them all (the stamps go on), ab alternates it with the DM_AB phases
    if (g_tu_manual) return;
    tu_tick_step();
}
static id<MTLBuffer> dummy_buf(void) { static id<MTLBuffer> b; if (!b) { b = [g_dev newBufferWithLength:64 << 10 options:MTLResourceStorageModeShared]; res_add(b); } return b; }
static uint64_t dummy_buf_gpu(void) { static uint64_t gpu; if (!gpu) gpu = dummy_buf().gpuAddress; return gpu; }
static int img_atomic_ok(id<MTLTexture> t, const nvn_rbind *b);
// The texture of an image slot (a view of the shader's class and type when the texture's differ, img_fit), else the write sink. Caller holds g_rmu
static void *img_binding_tt(int tid, const nvn_rbind *b, uint64_t *rid, int *real, uint8_t *out_tt) {
    void *tv = NULL; uint8_t vtt = 0; uint32_t vpf = 0; *rid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, &vpf) : 0;
    __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
    uint8_t vsw = 0;
    if (t) {
        if (tid >= 0 && tid < g_ntreg && g_treg[tid].view == tv) vsw = g_treg[tid].view_sw;
        else { MTLTextureUsage tu = t.usage; vsw = (uint8_t)(((tu & MTLTextureUsageShaderWrite) != 0) | ((!(tu & MTLTextureUsageShaderWrite) && (t.parentTexture.usage & MTLTextureUsageShaderWrite)) ? 2u : 0u)); }
    }
    MTLPixelFormat apf = b->atom && vtt == MTLTextureTypeTextureBuffer ? img_atomic_pf(b->dpf, b->atom) : MTLPixelFormatInvalid;
    int atom_tbuf = t && apf != MTLPixelFormatInvalid && mtl_pf_bytes((MTLPixelFormat)vpf) == mtl_pf_bytes(apf) && ((MTLPixelFormat)vpf != apf || !img_atomic_ok(t, b));
    int swz_only = (vsw & 2u) != 0;
    if (__builtin_expect(t && (b->rw || b->atom) && !(vsw & 1u) && !swz_only && !atom_tbuf, 0)) {
        const tex_t *tt = tid >= 0 && tid < g_ntreg && g_treg[tid].ok ? &g_treg[tid].t : NULL;
        RED_ONCE(32, "texture bound to an image slot lacks the shader-write usage (texture ID %d, serial %llu, target %d, format %#x, flags %#x, Metal usage %#lx, parent usage %#lx, slot %u, writes %u)",
                 tid, tt ? (unsigned long long)tt->serial : 0ull, tt ? (int)tt->d.target : -1, tt ? (unsigned)tt->d.format : 0u, tt ? (unsigned)tt->d.flags : 0u,
                 (unsigned long)t.usage, (unsigned long)t.parentTexture.usage, (unsigned)b->reg, (unsigned)b->rw);
        t = nil;
    }
    if (__builtin_expect(t && (swz_only || atom_tbuf || vtt != b->dtt || img_needs_class_view_pf((MTLTextureType)vtt, (MTLPixelFormat)vpf, b->dpf) || (vtt != MTLTextureTypeTextureBuffer && pf_srgb_linear((MTLPixelFormat)vpf) != MTLPixelFormatInvalid)), 0)) {   // img_fit: a view of the shader's class, type, or of an sRGB's linear twin
        uint64_t r2 = 0; __unsafe_unretained id<MTLTexture> v = img_fit_for(tid, t, b->dpf, (MTLTextureType)b->dtt, b->atom, &r2);
        if (v) { t = v; *rid = r2; vtt = (uint8_t)b->dtt; } else if (swz_only) t = nil;
    }
    *real = t != nil;
    if (!t) { t = dummy_img(b->dtt, b->dpf); *rid = g_dummy_img_rid[b->dtt % DMY_NT][b->dpf & 3]; vtt = (uint8_t)b->dtt; }
    if (out_tt) *out_tt = vtt;
    return (__bridge void *)t;
}
static inline id<MTLTexture> img_binding(int tid, const nvn_rbind *b, uint64_t *rid, int *real) {
    return (__bridge id<MTLTexture>)img_binding_tt(tid, b, rid, real, NULL);
}
// ---------- The image pool (NVN_RB_IMGP) ----------
// An image whose handle the translator could not trace to one constant-buffer word (from c2, a uniform buffer, game memory or computed arithmetic; BindlessElimination)
// indexes this table by the handle's image ID, as a sampled texture indexes the texture pool (pool_gpu). Each table holds views of the shader's Metal type and pixel class (and leads
// at DMSH_POOL_BIAS for buffer images, as pool_gpu does for BUFFER tables) and the write sink everywhere else. Caller holds g_rmu.
#define IMG_POOLS 16
typedef struct {
    int dtt, dpf, rw, atom, base, capacity;
    uint64_t rg, sg, sg_live, sub, trans_gen, sync_sub, dirty, vgen, sw, sp_over;
    id<MTLBuffer> buf;
    uint64_t gpu;
    pool_ids dead, trans, pkg, spkg, spkg_fb;
} img_pool;
static img_pool g_ipool[IMG_POOLS]; static int g_ipool_next;
static inline int img_spkg_covered(const img_pool *table, uint64_t vg, uint64_t sw) {
    return table && table->sp_over == g_sp_notes_over &&
           vg == g_sp_noted && sw == g_sp_notes_sw &&
           atomic_load_explicit(&g_prun_gen, memory_order_acquire) == g_prun_noted &&
           nvn_sparse_shadow_gen() == g_sp_sh_noted &&
           nvn_dirty_sparse_log_now() == g_sp_dlog_noted;
}
static size_t img_pool_table_bytes(void) {
    size_t used = 0;
    for (int k = 0; k < IMG_POOLS; k++) if (g_ipool[k].buf) used += g_ipool[k].buf.length;
    return used;
}
static int *g_ipool_ids, g_ipool_nids, g_ipool_cap; static uint64_t g_ipool_ids_rg; static int g_ipool_ids_implicit = -1;
static uint8_t *g_ipool_ids_in; static int g_ipool_ids_incap;
// Explicit NVN_TEXTURE_FLAGS_IMAGE registrations for image_prepare_shader, kept incrementally via REG_LOG so Switch 2's full-pool implicit list is not scanned on every dispatch.
static int *g_ipool_img_ids, g_ipool_img_nids, g_ipool_img_cap; static uint64_t g_ipool_img_rg;
static int *g_ipool_img_gws_ids, g_ipool_img_ngws, g_ipool_img_gws_cap;   // IMAGE IDs in non-virtual CPU-accessible pools
static int *g_ipool_img_sp_ids, g_ipool_img_nsp, g_ipool_img_sp_cap;      // non-buffer IMAGE IDs in sparse pools
static int *g_ipool_img_dead_ids, g_ipool_img_ndead, g_ipool_img_dead_cap;   // IMAGE IDs whose pool storage was not live when seen (re-checked on REG_POOL)
static uint8_t *g_ipool_img_in; static int g_ipool_img_incap;   // bit 0: img_ids, bit 1: gws_ids, bit 2: sp_ids, bit 3: dead_ids

static int img_pool_target_ok(const treg_t *r, int want) {
    int tgt = r->has_v && r->v.set_target ? r->v.target : r->t.d.target;
    int have = tgt == NVN_TEXTURE_TARGET_BUFFER ? (int)MTLTextureTypeTextureBuffer : (int)ttype(tgt, MTLTextureType2D);
    return have == want || pool_bridge_pair(have, want);
}
static int img_pool_implicit(const tex_t *t) {
    return !t->has_layout && t->d.samples <= 1 && !(t->d.flags & NVN_TEXTURE_FLAGS_VIDEO_DECODE)
        && !fmt_compressed(t->d.format) && !fmt_depth(t->d.format);
}
static int img_pool_writable_format(MTLPixelFormat pf, int target) {
    if (target == NVN_TEXTURE_TARGET_BUFFER) return (tbuf_usage(pf) & MTLTextureUsageShaderWrite) != 0;
    // Metal's packed 16-bit formats can be rendered into but do not support storage writes.
    return mtl_pf_bytes(pf) && pf != MTLPixelFormatB5G6R5Unorm && pf != MTLPixelFormatA1BGR5Unorm &&
        pf != MTLPixelFormatABGR4Unorm && pf != MTLPixelFormatBGR5A1Unorm;
}
static int img_pool_matches(const treg_t *r, const nvn_rbind *b) {
    if (!r->ok || r->gone || !img_pool_target_ok(r, b->dtt) || (!r->view && !tex_storage_live(&r->t))) return 0;
    int explicit_image = (r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) != 0;
    if (!b->atom) {
        if (!explicit_image && !dm_sdk_ounce()) return 0;
        // Neither NVN image loads/stores (SULD/SUST) nor Metal storage images operate on compressed or depth formats, nor implicit MSAA/video textures (mirrors img_usage).
        if (fmt_compressed(r->t.d.format) || fmt_depth(r->t.d.format)) return 0;
        if (!explicit_image && (r->t.d.samples > 1 || (r->t.d.flags & NVN_TEXTURE_FLAGS_VIDEO_DECODE))) return 0;
        if (b->rw) {
            uint32_t base_pf = 0;
            if (!nvn_fmt_to_mtl(r->t.d.format, &base_pf, NULL) || !img_pool_writable_format((MTLPixelFormat)base_pf, r->t.d.target)) return 0;
        }
        return 1;
    }
    if (!explicit_image && (!img_pool_implicit(&r->t) || tex_from_storage(&r->t))) return 0;

    uint32_t base_pf = 0, view_pf = 0;
    if (!nvn_fmt_to_mtl(r->t.d.format, &base_pf, NULL)) return 0;
    if (r->has_v && r->v.set_format && !nvn_fmt_to_mtl(r->v.format, &view_pf, NULL)) return 0;
    MTLPixelFormat pf = (MTLPixelFormat)(view_pf ? view_pf : base_pf);
    MTLPixelFormat apf = img_atomic_pf(b->dpf, b->atom);
    if (apf == MTLPixelFormatInvalid) return 0;
    if (r->t.d.target == NVN_TEXTURE_TARGET_BUFFER) {
        size_t need = mtl_pf_bytes(apf);
        return !rgb3_comp_bytes(r->t.d.format) && mtl_pf_bytes(pf) == need && mtl_pf_bytes((MTLPixelFormat)base_pf) == need;
    }
    return pf == apf;
}
static void img_pool_note_bound(int st) {   // caller holds g_rmu; a texture registered with RegisterTexture and bound to an image slot (Snowdrop) gets IMAGE intent so img_pool includes it
    if ((unsigned)st >= 6) return;
    for (int k = 0; k < 32; k++) {
        int tid = bound_tex_id(bound_img(st, k));
        if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone && !(g_treg[tid].t.d.flags & NVN_TEXTURE_FLAGS_IMAGE)) {
            imshape_treg_idx(tid, &g_treg[tid].t, 0);
            g_treg[tid].t.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
            reg_bump(tid, 0);
        }
    }
}
static void img_pool_id_add(int id_) {
    if (id_ < 0) return;
    if (!g_ipool_ids_in || id_ >= g_ipool_ids_incap) {
        int nc = id_ + 4096;
        g_ipool_ids_in = realloc_or_die(g_ipool_ids_in, (size_t)nc, "image pool membership");
        memset(g_ipool_ids_in + g_ipool_ids_incap, 0, (size_t)(nc - g_ipool_ids_incap));
        g_ipool_ids_incap = nc;
    }
    if (g_ipool_ids_in[id_]) return;
    g_ipool_ids_in[id_] = 1;
    if (g_ipool_nids == g_ipool_cap) { g_ipool_cap = g_ipool_cap ? g_ipool_cap * 2 : 64; g_ipool_ids = realloc_or_die(g_ipool_ids, (size_t)g_ipool_cap * sizeof *g_ipool_ids, "the image pool"); }
    g_ipool_ids[g_ipool_nids++] = id_;
}
static void img_pool_ids(void) {   // registered candidates, maintained incrementally via REG_LOG; caller holds g_rmu
    uint64_t rg = atomic_load(&g_reg_gen);
    int implicit = dm_sdk_ounce();
    if (rg == g_ipool_ids_rg && implicit == g_ipool_ids_implicit) return;
    if (g_ipool_ids_rg && implicit == g_ipool_ids_implicit && rg - g_ipool_ids_rg < REG_LOG) {
        int known = 1;
        for (uint64_t g = g_ipool_ids_rg + 1; g <= rg && known; g++) {
            int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
            if (!known) break;
            if (nsamp == 0 && nid_ >= 0 && nid_ < g_ntreg && g_treg[nid_].ok && !g_treg[nid_].gone &&
                ((g_treg[nid_].t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || implicit))
                img_pool_id_add(nid_);
        }
        if (known) { g_ipool_ids_rg = rg; return; }
    }
    if (g_ipool_ids_in) memset(g_ipool_ids_in, 0, (size_t)g_ipool_ids_incap);
    g_ipool_nids = 0;
    for (int id_ = 0; id_ < g_ntreg; id_++) {
        const treg_t *r = &g_treg[id_];
        if (!r->ok || r->gone || (!(r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) && !implicit)) continue;
        img_pool_id_add(id_);
    }
    g_ipool_ids_rg = rg; g_ipool_ids_implicit = implicit;
}
static void img_pool_img_add(int id_) {
    if (id_ < 0 || id_ >= g_ntreg) return;
    const treg_t *r = &g_treg[id_];
    if (!r->ok || r->gone || !(r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE)) return;
    if (!g_ipool_img_in || id_ >= g_ipool_img_incap) {
        int nc = id_ + 4096;
        g_ipool_img_in = realloc_or_die(g_ipool_img_in, (size_t)nc, "explicit image pool membership");
        memset(g_ipool_img_in + g_ipool_img_incap, 0, (size_t)(nc - g_ipool_img_incap));
        g_ipool_img_incap = nc;
    }
    if (!(g_ipool_img_in[id_] & 1u)) {
        g_ipool_img_in[id_] |= 1u;
        if (g_ipool_img_nids == g_ipool_img_cap) { g_ipool_img_cap = g_ipool_img_cap ? g_ipool_img_cap * 2 : 64; g_ipool_img_ids = realloc_or_die(g_ipool_img_ids, (size_t)g_ipool_img_cap * sizeof *g_ipool_img_ids, "explicit image pool"); }
        g_ipool_img_ids[g_ipool_img_nids++] = id_;
    }
    if (!(g_ipool_img_in[id_] & 2u) && r->t.pool && !(r->t.pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL))) {
        g_ipool_img_in[id_] |= 2u;
        if (g_ipool_img_ngws == g_ipool_img_gws_cap) { g_ipool_img_gws_cap = g_ipool_img_gws_cap ? g_ipool_img_gws_cap * 2 : 64; g_ipool_img_gws_ids = realloc_or_die(g_ipool_img_gws_ids, (size_t)g_ipool_img_gws_cap * sizeof *g_ipool_img_gws_ids, "explicit image pool gws"); }
        g_ipool_img_gws_ids[g_ipool_img_ngws++] = id_;
    }
    if (!(g_ipool_img_in[id_] & 4u) && r->t.d.target != NVN_TEXTURE_TARGET_BUFFER && r->t.pool && nvn_sparse_pool(r->t.pool)) {
        g_ipool_img_in[id_] |= 4u;
        if (g_ipool_img_nsp == g_ipool_img_sp_cap) { g_ipool_img_sp_cap = g_ipool_img_sp_cap ? g_ipool_img_sp_cap * 2 : 64; g_ipool_img_sp_ids = realloc_or_die(g_ipool_img_sp_ids, (size_t)g_ipool_img_sp_cap * sizeof *g_ipool_img_sp_ids, "explicit image pool sparse"); }
        g_ipool_img_sp_ids[g_ipool_img_nsp++] = id_;
    }
    if (!(g_ipool_img_in[id_] & 8u) && !tex_storage_live(&r->t)) {
        g_ipool_img_in[id_] |= 8u;
        if (g_ipool_img_ndead == g_ipool_img_dead_cap) { g_ipool_img_dead_cap = g_ipool_img_dead_cap ? g_ipool_img_dead_cap * 2 : 64; g_ipool_img_dead_ids = realloc_or_die(g_ipool_img_dead_ids, (size_t)g_ipool_img_dead_cap * sizeof *g_ipool_img_dead_ids, "explicit image pool dead"); }
        g_ipool_img_dead_ids[g_ipool_img_ndead++] = id_;
    }
}
static void img_pool_explicit_ids(void) {   // caller holds g_rmu; maintains compact lists of NVN_TEXTURE_FLAGS_IMAGE IDs incrementally
    uint64_t rg = atomic_load(&g_reg_gen);
    if (rg == g_ipool_img_rg) return;
    if (g_ipool_img_rg && rg - g_ipool_img_rg < REG_LOG) {
        int known = 1;
        for (uint64_t g = g_ipool_img_rg + 1; g <= rg && known; g++) {
            int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
            if (!known) break;
            if (nsamp == 0) img_pool_img_add(nid_);
        }
        if (known) { g_ipool_img_rg = rg; return; }
    }
    if (g_ipool_img_in) memset(g_ipool_img_in, 0, (size_t)g_ipool_img_incap);
    g_ipool_img_nids = 0; g_ipool_img_ngws = 0; g_ipool_img_nsp = 0; g_ipool_img_ndead = 0;
    for (int id_ = 0; id_ < g_ntreg; id_++) img_pool_img_add(id_);
    g_ipool_img_rg = rg;
}
// One element of an image pool table: a view matching the shader's declared Metal type and pixel class (and writable when b->rw), or 0 (write sink) without logging mismatches
// or triggering format-view upgrades on unrelated textures. Uses vc_get/vc_put directly so simultaneous image pools of different types or classes do not clobber r->im. Caller holds g_rmu.
enum { IMG_POOL_TRANSIENT = 1, IMG_POOL_PKG = 2, IMG_POOL_RETIRED = 4, IMG_POOL_SPARSE = 8, IMG_POOL_SPARSE_FB = 16 };
static int img_pool_elem(int tid, const nvn_rbind *b, uint64_t *rid, uint32_t *lead, int *flags, int *dead) {
    if (tid < 0 || tid >= g_ntreg) return 0;
    treg_t *r = &g_treg[tid];
    if (!r->ok || r->gone || !img_pool_target_ok(r, b->dtt)) return 0;
    if (!r->view && !tex_storage_live(&r->t)) { if (dead) *dead = 1; return 0; }
    if (!img_pool_matches(r, b)) return 0;
    if (!r->view && r->evicted && !own_peek_ref(r->t.serial) && ((r->retired && r->t.d.target != NVN_TEXTURE_TARGET_BUFFER) || !alias_shared(&r->t))) return 0;
    uint8_t type = 0;
    uint32_t format = 0;
    void *tv = NULL; uint64_t tr = tex_fast_rid_meta(tid, &tv, &type, &format);
    id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
    if (!t || !tr) {
        if (!r->view) *flags |= (r->t.pool && nvn_sparse_pool(r->t.pool)) ? IMG_POOL_SPARSE_FB : IMG_POOL_PKG;
        return 0;
    }
    if (r->evicted) r->evicted = 0;
    if (!treg_fam_pool_ok(tid, t, r->t.serial)) return 0;
    const MTLTextureType have = (MTLTextureType)type, want = (MTLTextureType)b->dtt;
    const MTLPixelFormat source = (MTLPixelFormat)format;
    const int cls = img_needs_class_view_pf(have, source, b->dpf);
    const MTLPixelFormat lin = have != MTLTextureTypeTextureBuffer ? pf_srgb_linear(source) : MTLPixelFormatInvalid;
    const int writable = (t.usage & MTLTextureUsageShaderWrite) != 0;
    const MTLPixelFormat apf = b->atom && have == MTLTextureTypeTextureBuffer && want == MTLTextureTypeTextureBuffer ? img_atomic_pf(b->dpf, b->atom) : MTLPixelFormatInvalid;
    const int atom_tbuf = apf != MTLPixelFormatInvalid && mtl_pf_bytes(source) == mtl_pf_bytes(apf) && (source != apf || !img_atomic_ok(t, b));
    int needs_view = have != want || cls || lin != MTLPixelFormatInvalid || atom_tbuf;
    id<MTLTexture> base = t;
    NSUInteger l0 = 0, s0 = 0;
    // A matching writable view already supplies the exact resource ID. Only follow its parents
    // when the image needs a different view or the swizzle may have removed write usage.
    if (!writable || needs_view) {
        for (id<MTLTexture> parent; (parent = base.parentTexture); base = parent) {
            l0 += base.parentRelativeLevel;
            s0 += base.parentRelativeSlice;
        }
        const int swz_only = !writable && base != t && (base.usage & MTLTextureUsageShaderWrite);
        if (b->rw && !writable && !swz_only && !atom_tbuf) return 0;
        needs_view |= swz_only;
    }
    if (needs_view) {
        size_t nb = mtl_pf_bytes(source); int u = b->dpf == NVN_DPF_UINT;
        MTLPixelFormat pf = atom_tbuf ? apf
                          : !cls ? (lin != MTLPixelFormatInvalid ? lin : source) : b->dpf == NVN_DPF_FLOAT ? tbuf_view_format(source, b->dpf)
                          : nb == 1 ? (u ? MTLPixelFormatR8Uint : MTLPixelFormatR8Sint) : nb == 2 ? (u ? MTLPixelFormatR16Uint : MTLPixelFormatR16Sint)
                          : nb == 4 ? (u ? MTLPixelFormatR32Uint : MTLPixelFormatR32Sint) : nb == 8 ? (u ? MTLPixelFormatRG32Uint : MTLPixelFormatRG32Sint)
                          : nb == 16 ? (u ? MTLPixelFormatRGBA32Uint : MTLPixelFormatRGBA32Sint) : MTLPixelFormatInvalid;
        NSUInteger ns = have != want ? fit_layers(t, want) : have == MTLTextureType3D ? 1 : t.arrayLength * (have == MTLTextureTypeCube || have == MTLTextureTypeCubeArray ? 6 : 1);
        if (pf == MTLPixelFormatInvalid || !ns) return 0;
        if ((want == MTLTextureTypeCube || want == MTLTextureTypeCubeArray) && t.width != t.height) return 0;
        if (cls && !(base.usage & MTLTextureUsagePixelFormatView)) return 0;
        vc_key k; memset(&k, 0, sizeof k); k.pf = (uint32_t)pf; k.tt = (uint8_t)want; k.l0 = (uint32_t)l0; k.nl = (uint32_t)t.mipmapLevelCount; k.s0 = (uint32_t)s0; k.ns = (uint32_t)ns;
        k.sw[0] = MTLTextureSwizzleRed; k.sw[1] = MTLTextureSwizzleGreen; k.sw[2] = MTLTextureSwizzleBlue; k.sw[3] = MTLTextureSwizzleAlpha;
        NvPkg *pkg = nil;
        id<MTLTexture> v = vc_get_registered(base, &k, r->t.serial, &pkg);
        if (!v) {
            v = want == MTLTextureTypeTextureBuffer && base.textureType == MTLTextureTypeTextureBuffer && base.buffer && pf_atomic(pf)
              ? tbuf_format_view(base, pf)
              : [base newTextureViewWithPixelFormat:pf textureType:want levels:NSMakeRange(l0, t.mipmapLevelCount) slices:NSMakeRange(s0, ns)];
            if (v && !vc_put_registered(base, r->t.pool, &k, v, pkg)) { defer_obj_release(v); *flags |= IMG_POOL_TRANSIENT; }
        }
        if (!v) return 0;
        t = v; tr = v.gpuResourceID._impl;
    }
    if (b->atom && !img_atomic_ok(t, b)) return 0;
    if (lead && t.textureType == MTLTextureTypeTextureBuffer) *lead = tbuf_lead(tid, t);
    if (__builtin_expect(g_res_check_on, 0)) res_check(t, "img_pool_gpu", tid);
    if (r->view_pkg) {
        if (treg_sampled_pkg(r)) treg_sampled_pkg_add(tid);   // tracked per-page by treg_sampled_pkg_notes -> g_ser_gen, as in pool_entry
        else if (r->t.pool && nvn_sparse_pool(r->t.pool)) {
            id h = r->t.serial ? (__bridge id)own_peek_ref(r->t.serial) : nil;
            NvPkg *pk = [h isKindOfClass:[NvPkg class]] ? (NvPkg *)h : nil;
            int sp_sel_ok = r->sp && r->view && r->t.serial && r->t.d.target != NVN_TEXTURE_TARGET_BUFFER &&
                            pk && (pk->ps || !pk->sp_untracked);
            *flags |= sp_sel_ok ? IMG_POOL_SPARSE : IMG_POOL_SPARSE_FB;
        }
        else *flags |= IMG_POOL_PKG;
    }
    if (r->retired && r->view) *flags |= r->transient_sub == g_sub_serial ? IMG_POOL_TRANSIENT : IMG_POOL_RETIRED;
    *rid = tr;
    return 1;
}
static uint64_t img_pool_gpu(const nvn_rbind *b, int base, __unsafe_unretained id<MTLBuffer> *out) {   // caller holds g_rmu
    if (b->rw || b->atom) tex_wf_note_rw_img();
    uint64_t rg = atomic_load(&g_reg_gen), sg = atomic_load(&g_ser_gen), sg_live = atomic_load(&g_ser_live_gen), dg = nvn_dirty_now(), vg = nvn_sparse_gen(), sw = nvn_dirty_sparse_writes();
    uint64_t need_rg = g_sub_reg_gen ? g_sub_reg_gen : rg;
    uint64_t need_sg = g_sub_ser_gen ? g_sub_ser_gen : sg;
    const int capacity = g_tpool_n;
    img_pool *table = NULL;
    for (int i = 0; i < IMG_POOLS; i++) if (g_ipool[i].buf && g_ipool[i].dtt == b->dtt && g_ipool[i].dpf == b->dpf &&
        g_ipool[i].rw == b->rw && g_ipool[i].atom == b->atom && g_ipool[i].base == base) {
        table = &g_ipool[i];
        int pkg_chg = (table->pkg.n != 0) && (table->dirty != dg);
        int spkg_raw = (table->vgen != vg || table->sw != sw);
        int spkg_cov = spkg_raw && img_spkg_covered(table, vg, sw);
        int spkg_chg = spkg_raw && (table->spkg.n < 0 || (table->spkg.n > 0 && !spkg_cov));
        int spkg_fb_chg = spkg_raw && (table->spkg_fb.n != 0);
        int stale_ = (table->sub && table->sub != g_sub_serial) || (table->trans_gen && table->trans_gen != g_treg_trans_gen);
        if (table->rg >= need_rg && table->sg >= need_sg && table->sg_live == sg_live && !stale_ && !pkg_chg && !spkg_chg && !spkg_fb_chg) {
            if (spkg_raw && table->spkg.n > 0) {
                g_stat_ipool_spkg_sel_skip++;
                table->vgen = vg; table->sw = sw; table->sp_over = g_sp_notes_over;
            }
            table->sync_sub = g_sub_serial;
            *out = table->buf;
            return table->gpu;
        }
        break;
    }
    int n = pool_table_len(g_ntreg - base, capacity > base ? capacity - base : 0);
    size_t metadata = b->dtt == (uint8_t)MTLTextureTypeTextureBuffer ? 4 * (size_t)(n + 1) : 0;
    size_t lead_off = DMSH_POOL_HEAD + 8 * (size_t)(n + 1);
    size_t bytes = lead_off + metadata;
    int sub_stale = table && table->sub && table->sub != g_sub_serial;
    int trans_reset = table && table->trans_gen && table->trans_gen != g_treg_trans_gen;
    int stale = sub_stale || trans_reset;
    int pkg_chg = table && (table->pkg.n != 0) && (table->dirty != dg);
    int spkg_raw = table && (table->vgen != vg || table->sw != sw);
    int spkg_cov = spkg_raw && img_spkg_covered(table, vg, sw);
    int spkg_chg = spkg_raw && (table->spkg.n < 0 || (table->spkg.n > 0 && !spkg_cov));
    int spkg_fb_chg = spkg_raw && (table->spkg_fb.n != 0);
    // Incremental update: inspect only IDs touched by registrations, storage notes, memory pool changes (dead), submission retirement (trans),
    // or guest writes/sparse remaps (pkg / spkg), keeping the existing table buffer and g_psnap_gen when no entry changed (mirrors pool_walk).
    if (table && table->buf && !trans_reset && table->capacity == capacity && *(const uint32_t *)table->buf.contents == (uint32_t)n) do {
        if (rg - table->rg >= REG_LOG || sg - table->sg >= SER_LOG) break;
        static int *ids; static size_t idcap; size_t nid = 0; int known = 1, pools = 0;
        ids_begin(5);
        #define IPOOL_ID(x) do { int _id = (x), _i = _id - base; if (_i >= 0 && _i < n) { \
            if (_id >= g_pids[5].cap) { int _c = _id + 4096; g_pids[5].stamp = realloc_or_die(g_pids[5].stamp, (size_t)_c * sizeof *g_pids[5].stamp, "the pool tables' ID lists"); \
                memset(g_pids[5].stamp + g_pids[5].cap, 0, (size_t)(_c - g_pids[5].cap) * sizeof *g_pids[5].stamp); g_pids[5].cap = _c; } \
            if (g_pids[5].stamp[_id] != g_pids[5].cur) { g_pids[5].stamp[_id] = g_pids[5].cur; \
                if (nid == idcap) { idcap = idcap ? idcap * 2 : 256; ids = realloc_or_die(ids, idcap * sizeof *ids, "the image pool patch"); } ids[nid++] = _id; } } } while (0)
        for (uint64_t g = table->rg + 1; g <= rg && known; g++) {
            int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
            if (!known) break;
            if (nsamp == REG_POOL) pools = 1;
            else if (nsamp == 0) IPOOL_ID(nid_);
        }
        if (known && table->sg != sg) {
            for (uint64_t g = table->sg + 1; g <= sg && known; g++) {
                uint64_t serial = 0; known = own_note_at(g, &serial);
                if (known && serial) for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &serial); k && nid < POOL_IDS_MAX; k = g_treg[k - 1].next) IPOOL_ID(k - 1);
            }
        }
        if (known && pools) {
            if (table->dead.n < 0) break;
            for (int k = 0; k < table->dead.n; k++) IPOOL_ID(table->dead.v[k]);
        }
        if (known && sub_stale) {
            if (table->trans.n < 0) break;
            for (int k = 0; k < table->trans.n; k++) IPOOL_ID(table->trans.v[k]);
        }
        if (known && (pkg_chg || pools)) {
            if (table->pkg.n < 0) break;
            for (int k = 0; k < table->pkg.n; k++) IPOOL_ID(table->pkg.v[k]);
        }
        if (known && (spkg_chg || pools)) {
            if (table->spkg.n < 0) break;
            for (int k = 0; k < table->spkg.n; k++) IPOOL_ID(table->spkg.v[k]);
        }
        if (known && (spkg_fb_chg || pools)) {
            if (table->spkg_fb.n < 0) break;
            for (int k = 0; k < table->spkg_fb.n; k++) IPOOL_ID(table->spkg_fb.v[k]);
        }
        #undef IPOOL_ID
        if (!known || nid >= POOL_IDS_MAX) break;
        const uint8_t *old_c = (const uint8_t *)table->buf.contents;
        const uint64_t *old_e = (const uint64_t *)(const void *)(old_c + DMSH_POOL_HEAD);
        const uint32_t *old_leads = metadata ? (const uint32_t *)(const void *)(old_c + lead_off) : NULL;
        uint64_t dummy = old_e[n];
        int tk = POOL_SNAPS + (int)(table - g_ipool);
        uint64_t lpos = 0;
        id<MTLBuffer> buf = nil; uint64_t *be = NULL; uint32_t *bleads = NULL; int alloc_failed = 0;
        pool_ids nd = {0}, nt = {0}, np = {0}, ns = {0}, nsfb = {0}; ids_begin(2); ids_begin(3); ids_begin(4);
        int dead_kept = !pools, trans_kept = !sub_stale && table->trans.n == 0;
        if (!dead_kept) ids_begin(0);
        if (!trans_kept) {
            ids_begin(1);
            if (!sub_stale) {
                if (table->trans.n < 0) nt.n = -1;
                else for (int k = 0; k < table->trans.n; k++) { int id_ = table->trans.v[k]; if (id_ >= 0 && id_ < g_ntreg && g_treg[id_].ok && !g_treg[id_].gone && g_treg[id_].retired && g_treg[id_].view && g_treg[id_].transient_sub == g_sub_serial) ids_add(1, &nt, id_); }
            }
        }
        if (!pkg_chg && !pools) ids_keep(2, &np, &table->pkg);
        int has_ret_trans = table->trans_gen != 0;
        g_pool_walk = 1; g_ipool_rw_walk = b->rw || b->atom;
        for (size_t k = 0; k < nid; k++) {
            int id_ = ids[k], i = id_ - base; if (i < 0 || i >= n) continue;
            uint64_t rid = 0; uint32_t lead = 0; int flags = 0, d = 0;
            int found = img_pool_elem(id_, b, &rid, metadata ? &lead : NULL, &flags, &d);
            uint64_t nv = found ? rid : dummy; uint32_t nl = found ? lead : 0;
            if (d) {
                if (dead_kept) { ids_begin(0); ids_keep(0, &nd, &table->dead); dead_kept = 0; }
                ids_add(0, &nd, id_);
            }
            if (flags & IMG_POOL_TRANSIENT) {
                if (trans_kept) { ids_begin(1); trans_kept = 0; }
                ids_add(1, &nt, id_);
            }
            if (flags & (IMG_POOL_TRANSIENT | IMG_POOL_RETIRED)) has_ret_trans = 1;
            if (flags & IMG_POOL_PKG) ids_add(2, &np, id_);
            if (flags & IMG_POOL_SPARSE) ids_add(3, &ns, id_);
            if (flags & IMG_POOL_SPARSE_FB) ids_add(4, &nsfb, id_);
            int chg = nv != (be ? be[i] : old_e[i]) || (metadata && nl != (bleads ? bleads[i] : old_leads[i]));
            // A retired transient view re-resolved for a new submission must not alias the previous submission's table buffer.
            if (!chg && !(sub_stale && (flags & IMG_POOL_TRANSIENT))) continue;
            if (!buf) {
                buf = pool_patch_take_k(tk, table->buf, metadata != 0);
                if (!buf) { alloc_failed = 1; break; }
                lpos = g_plog[tk].n;
                uint8_t *c = buf.contents;
                be = (uint64_t *)(void *)(c + DMSH_POOL_HEAD);
                bleads = metadata ? (uint32_t *)(void *)(c + lead_off) : NULL;
            }
            be[i] = nv;
            if (bleads) bleads[i] = nl;
            plog_add_lead_k(tk, (uint32_t)i, nv, nl);
        }
        g_pool_walk = 0; g_ipool_rw_walk = 0;
        if (alloc_failed) { free(nd.v); free(nt.v); free(np.v); free(ns.v); free(nsfb.v); break; }
        for (size_t k = 0; k < nid; k++) { int id_ = ids[k], i = id_ - base; if (i >= 0 && i < n) { ids_mark(3, id_); ids_mark(4, id_); } }
        if (!spkg_chg && !pools) ids_keep(3, &ns, &table->spkg);
        if (!spkg_fb_chg && !pools) ids_keep(4, &nsfb, &table->spkg_fb);
        if (spkg_raw && table->spkg.n > 0) {
            if (!spkg_chg && !pools) g_stat_ipool_spkg_sel_skip++;
            else if (spkg_chg) g_stat_ipool_spkg_fallback++;
        }
        if (!dead_kept) { free(table->dead.v); table->dead = nd; }
        if (!trans_kept) { free(table->trans.v); table->trans = nt; }
        free(table->pkg.v); free(table->spkg.v); free(table->spkg_fb.v);
        table->rg = rg; table->sg = sg; table->sg_live = sg_live; table->sub = table->trans.n ? g_sub_serial : 0; table->trans_gen = has_ret_trans ? g_treg_trans_gen : 0; table->sync_sub = g_sub_serial; table->dirty = dg; table->vgen = vg; table->sw = sw; table->sp_over = g_sp_notes_over;
        table->pkg = np; table->spkg = ns; table->spkg_fb = nsfb;
        if (!buf) { g_stat_ipool_kept++; *out = table->buf; return table->gpu; }
        pool_table_give(table->buf, tk, lpos);
        table->buf = buf; table->gpu = buf.gpuAddress;
        g_psnap_gen++; g_stat_ipool_patched++;
        *out = buf; return table->gpu;
    } while (0);
    if (spkg_chg) g_stat_ipool_spkg_fallback++;
    id<MTLBuffer> buf = pool_table_take(bytes);
    if (!buf) {
        RED_ONCE(187, "no memory for an image pool table of %d IDs at base %d: keeping a resident table or the write sink", n, base);
        if (table && table->buf && !stale && (table->sync_sub == g_sub_serial || (table->rg == rg && table->sg == sg && !pkg_chg && !spkg_chg && !spkg_fb_chg))) { *out = table->buf; return table->gpu; }
        return pool_fallback_table(0, 1, b->dtt, b->dpf, b->atom, out);
    }
    uint8_t *c = buf.contents;
    uint64_t *e = (uint64_t *)(void *)(c + DMSH_POOL_HEAD);
    uint32_t *leads = metadata ? (uint32_t *)(void *)(c + lead_off) : NULL;
    img_pool_ids();
    memset(c, 0, DMSH_POOL_HEAD);
    *(uint32_t *)c = (uint32_t)n;
    *(uint32_t *)(void *)(c + DMSH_POOL_BIAS) = leads ? (uint32_t)lead_off : 0;
    if (b->rw && b->dtt != MTLTextureTypeTextureBuffer) *(uint64_t *)(void *)(c + 8) = img_seen_gpu();
    if (leads) memset(leads, 0, metadata);
    id<MTLTexture> sink = b->atom ? dummy_img_atomic(b->dtt, b->dpf, b->atom == 2) : dummy_img(b->dtt, b->dpf);
    uint64_t dummy = sink.gpuResourceID._impl;
    for (int i = 0; i <= n; i++) e[i] = dummy;
    pool_ids nd = {0}, nt = {0}, np = {0}, ns = {0}, nsfb = {0}; ids_begin(0); ids_begin(1); ids_begin(2); ids_begin(3); ids_begin(4);
    int real = 0, has_ret_trans = 0;
    g_pool_walk = 1; g_ipool_rw_walk = b->rw || b->atom;
    for (int k = 0; k < g_ipool_nids; k++) {
        int id_ = g_ipool_ids[k], i = id_ - base; if (i < 0 || i >= n) continue;
        uint64_t rid = 0; uint32_t lead = 0;
        int flags = 0, d = 0;
        int found = img_pool_elem(id_, b, &rid, leads ? &lead : NULL, &flags, &d);
        e[i] = found ? rid : dummy;
        if (leads) leads[i] = found ? lead : 0;
        if (d) ids_add(0, &nd, id_);
        if (flags & IMG_POOL_TRANSIENT) ids_add(1, &nt, id_);
        if (flags & (IMG_POOL_TRANSIENT | IMG_POOL_RETIRED)) has_ret_trans = 1;
        if (flags & IMG_POOL_PKG) ids_add(2, &np, id_);
        if (flags & IMG_POOL_SPARSE) ids_add(3, &ns, id_);
        if (flags & IMG_POOL_SPARSE_FB) ids_add(4, &nsfb, id_);
        real += found;
    }
    g_pool_walk = 0; g_ipool_rw_walk = 0;
    if (!table) table = &g_ipool[g_ipool_next++ % IMG_POOLS];
    pool_table_give(table->buf, -1, 0);
    free(table->dead.v); free(table->trans.v); free(table->pkg.v); free(table->spkg.v); free(table->spkg_fb.v);
    plog_build_k(POOL_SNAPS + (int)(table - g_ipool), n, metadata != 0);
    *table = (img_pool){.dtt=b->dtt, .dpf=b->dpf, .rw=b->rw, .atom=b->atom, .base=base, .capacity=capacity,
        .rg=rg, .sg=sg, .sg_live=sg_live, .sub=nt.n ? g_sub_serial : 0, .trans_gen=has_ret_trans ? g_treg_trans_gen : 0, .sync_sub=g_sub_serial, .dirty=dg, .vgen=vg, .sw=sw, .sp_over=g_sp_notes_over, .buf=buf, .gpu=buf.gpuAddress, .dead=nd, .trans=nt, .pkg=np, .spkg=ns, .spkg_fb=nsfb};
    g_psnap_gen++; g_stat_ipool_builds++;
    static int logged; if (logged++ < 8) MLOG("image pool (Metal type %d, class %d, %s): %d IDs, %d candidates, %d viewed for the shader", b->dtt, b->dpf, b->atom ? "atomic" : b->rw ? "rw" : "ro", n, g_ipool_nids, real);
    *out = buf; return table->gpu;
}
// Resolve shader image writes before an encoder is opened. Snowdrop's cf5ba107e29b51f4 writes a COMPRESSIBLE-only R16F texture registered with RegisterTexture, not RegisterImage.
// An image bind may follow rendering into a texture created without IMAGE; upgrading it inside encode_args would
// copy out of an attachment while its render pass was still open. Close that pass first, then replace the shared backing (all registered sampled views follow g_ser_gen).
static uint32_t ubo_handle(int stage, int reg, int off); static uint32_t push_handle(int stage, int off); static int ubo_tex_id(uint32_t h);
// A bindless image pool (NVN_RB_IMGP) only flags compressed-alias pairs for full-texture bcp_wrote propagation
// when the binding's target and pixel class match the uncompressed alias's native descriptor (non-atomic):
// otherwise every 2D/2DArray float image-pool dispatch copies every RGBA32UI/RG32UI virtual-texture atlas (Assassin's Creed Shadows: 935 4224x4224 copies/frame).
static int bcp_img_pool_match(const treg_t *r, const nvn_rbind *b) {
    if (b->atom) return 0;
    int tgt = r->has_v && r->v.set_target ? r->v.target : r->t.d.target;
    int have = tgt == NVN_TEXTURE_TARGET_BUFFER ? (int)MTLTextureTypeTextureBuffer : (int)ttype(tgt, MTLTextureType2D);
    if (have != b->dtt) return 0;
    if (S.tex_base != 0) return 1;   // g_img_seen_buf tracks base-0 IDs; keep conservative immediate sync for nonzero bases
    uint32_t base_pf = 0, view_pf = 0;
    if (!nvn_fmt_to_mtl(r->t.d.format, &base_pf, NULL)) return 0;
    if (r->has_v && r->v.set_format && !nvn_fmt_to_mtl(r->v.format, &view_pf, NULL)) return 0;
    return mtl_pf_dpf((MTLPixelFormat)(view_pf ? view_pf : base_pf)) == b->dpf;
}
static uint64_t image_prepare_one(int tid, const nvn_rbind *b, int bindless_pool) {
    if (tid < 0) return 0;
    os_unfair_lock_lock(&g_rmu);
    if (tid >= g_ntreg || !g_treg[tid].ok || g_treg[tid].gone ||
        (bindless_pool && (!(g_treg[tid].t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || !img_pool_matches(&g_treg[tid], b)))) { os_unfair_lock_unlock(&g_rmu); return 0; }
    treg_t *r = &g_treg[tid];
    // Buffer textures already get full ShaderWrite/ShaderAtomic usage at creation (tbuf_usage), never use compressed
    // image heaps, compressed-alias pairs, uncompressed block-linear aliases, atomic format aliasing, or render targets.
    if (r->t.d.target == NVN_TEXTURE_TARGET_BUFFER) {
        mtl_tex_gpu_written(&r->t);
        if (r->view && r->view_ser == treg_ep()) tex_wf_note_tex((__bridge id<MTLTexture>)r->view);
        os_unfair_lock_unlock(&g_rmu);
        return 0;
    }
    uint64_t ser = r->t.serial;
    int bcp_ok = !bindless_pool || bcp_img_pool_match(r, b);
    int cached_view = r->view && r->view_ser == treg_ep() && treg_view_fresh(r);
    void *cached_fam = cached_view ? r->view_fam : NULL;
    uint64_t cached_fam_wh = cached_view ? r->view_fam_wh : 0;
    int need_bcp = bcp_ok && atomic_load_explicit(&g_bcp_pair_gen, memory_order_relaxed) != 0;
    int need_ua = !bindless_pool && bcp_on();
    tex_t image;
    int have_image = 0;
    unsigned level = 0;
    id<MTLTexture> base = nil;
    if (cached_view) {
        mtl_tex_gpu_written(&r->t);
        if (r->sp) sparse_gpu_wrote(&r->t);
        base = (__bridge id<MTLTexture>)r->view;
        if (!bindless_pool) tu_wrote(base); else tex_wf_note_tex(base);
        while (base.parentTexture) base = base.parentTexture;
        col_cc_inv(base);
        if (need_bcp || need_ua) {
            image = r->t; image.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; have_image = 1;
            level = r->has_v && r->v.set_levels ? r->v.base_level : 0;
        }
    } else {
        image = r->t; image.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; have_image = 1;
        mtl_tex_gpu_written(&image);
        level = r->has_v && r->v.set_levels ? r->v.base_level : 0;
        int retired = r->retired;
        base = (__bridge id<MTLTexture>)tex_mtl_resolve(&image, NULL, retired, NULL); sparse_gpu_wrote(&image);
        if (!bindless_pool) tu_wrote(base); else tex_wf_note_tex(base);
        while (base.parentTexture) base = base.parentTexture;
        col_cc_inv(base);
    }
    int reinterpret = b->atom == 1 && b->dpf != NVN_DPF_FLOAT && base && tex_atomic_alias(base);
    int upgrade = base && (!(base.usage & MTLTextureUsageShaderWrite) || reinterpret);
    int need_fam_decomp = base && ((upgrade && !reinterpret) || (bindless_pool && (!cached_view || cached_fam)));
    if ((upgrade || need_fam_decomp) && !have_image) { image = r->t; image.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; have_image = 1; }
    os_unfair_lock_unlock(&g_rmu);
    if (need_fam_decomp) {
        NvImageHeap *o = cached_view && !upgrade ? (__bridge NvImageHeap *)cached_fam : fam_owner(base, NULL);
        if (o && ((bindless_pool && o->compressed) || (upgrade && !reinterpret))) {
            MTLTextureUsage add = (upgrade && !reinterpret) ? img_usage(&image, base.pixelFormat) : 0;
            fam_decompress(&image, base, add);
            os_unfair_lock_lock(&g_rmu);
            if (tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone) {
                base = tex_mtl_replay(&image); if (!bindless_pool) tu_wrote(base); else tex_wf_note_tex(base); while (base.parentTexture) base = base.parentTexture;
                reinterpret = b->atom == 1 && b->dpf != NVN_DPF_FLOAT && base && tex_atomic_alias(base);
                upgrade = base && (!(base.usage & MTLTextureUsageShaderWrite) || reinterpret);
            } else { base = nil; upgrade = 0; }
            os_unfair_lock_unlock(&g_rmu);
            cached_view = 0;
        }
    }
    if (need_bcp) bcp_wrote(&image, base, level);   // propagate image stores to a compressed-alias pair
    if (!bindless_pool && base) {
        if (need_ua) {
            if (b->img_rd || b->atom) ua_before_read(&image, base);
            else ua_before_write_only(&image, base);
            ua_pend_add(&image, base, 0, 0, 0, g_fb_bar);
        }
        int fam_ok = cached_view ? (!cached_fam || atomic_load_explicit(&((__bridge NvImageHeap *)cached_fam)->valid_wh, memory_order_acquire) == cached_fam_wh) : fam_is_valid(base);
        if (!fam_ok) fam_prepare_write(base, 0);   // clear a mismatched compressed family target before direct shader image writes
    }
    if (!upgrade) return ser;
    rp_end();
    os_unfair_lock_lock(&g_rmu);
    // A registration can change while the pass ends; resolve it again under the descriptor lock.
    if (tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone &&
        (!bindless_pool || ((g_treg[tid].t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) && img_pool_matches(&g_treg[tid], b)))) {
        image = g_treg[tid].t; image.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
        base = tex_mtl_replay(&image); while (base.parentTexture) base = base.parentTexture;
        reinterpret = b->atom == 1 && b->dpf != NVN_DPF_FLOAT && base && tex_atomic_alias(base);
        if (base && (!(base.usage & MTLTextureUsageShaderWrite) || reinterpret)) {
            if (reinterpret) tex_upgrade(&image, base, img_usage(&image, base.pixelFormat) | MTLTextureUsageShaderAtomic, b->dpf == NVN_DPF_UINT ? MTLPixelFormatR32Uint : MTLPixelFormatR32Sint);
            else tex_upgrade(&image, base, img_usage(&image, base.pixelFormat), base.pixelFormat);
            args_dirty_all();
        }
    }
    os_unfair_lock_unlock(&g_rmu);
    return ser;
}
static int bcp_kind(const tex_t *t);
static int bcp_find(const tex_t *t, tex_t *o);
// Cache of prepared bindless image pool classes across submissions/generations so repeat draws, dispatches, and submissions do not re-walk and re-resolve every IMAGE texture.
// Only IDs that actually have a compressed-alias pair (bcp_find != 0) are re-noted for bcp_wrote on cache hits because bcp_flush clears g_bcp_pend between encoders.
typedef struct {
    int valid, dtt, dpf, atom, base;
    uint64_t rg, sg, sg_live, gws_cg, spg, bcp_gen;
    int *bcp_ids, nbcp, bcp_cap;
} img_prep_ent;
static img_prep_ent g_iprep[IMG_POOLS]; static int g_iprep_next;
static void iprep_bcp_add(img_prep_ent *pe, int tid) {
    if (pe->nbcp < 0) pe->nbcp = 0;
    for (int i = 0; i < pe->nbcp; i++) if (pe->bcp_ids[i] == tid) return;
    if (!pe->bcp_ids || pe->nbcp >= pe->bcp_cap) { pe->bcp_cap = pe->bcp_cap ? pe->bcp_cap * 2 : 16; pe->bcp_ids = realloc_or_die(pe->bcp_ids, (size_t)pe->bcp_cap * sizeof *pe->bcp_ids, "image pool bcp"); }
    pe->bcp_ids[pe->nbcp++] = tid;
}
static void iprep_collect_comp_fams(const nvn_rbind *b, int **decomp_ids, int *decomp_cap, int *ndecomp) {
    // Caller holds g_rmu. Ounce lets writable bindless image pools address ordinary RegisterTexture entries without NVN_TEXTURE_FLAGS_IMAGE.
    // Inspect only live compressed resolution families (O(|g_comp_fams|)) via g_imshape_treg instead of scanning g_ipool_ids.
    if (!dm_sdk_ounce() || b->atom || !atomic_load_explicit(&g_image_heap_comp_n, memory_order_relaxed) ||
        !(b->dtt == MTLTextureType2D || pool_bridge_pair(MTLTextureType2D, b->dtt))) return;
    comp_fam_ent fams_stack[32], *fams = fams_stack;
    uint32_t nfams = 0;
    os_unfair_lock_lock(&g_comp_fam_lk);
    nfams = g_comp_fams_n;
    if (nfams > 32) fams = malloc(nfams * sizeof *fams);
    if (nfams && fams) memcpy(fams, g_comp_fams, nfams * sizeof *fams);
    else nfams = 0;
    os_unfair_lock_unlock(&g_comp_fam_lk);
    for (uint32_t fi = 0; fi < nfams; fi++) {
        const comp_fam_ent *fe = &fams[fi];
        if (fmt_compressed(fe->format) || fmt_depth(fe->format)) continue;
        if (b->rw) {
            uint32_t base_pf = 0;
            if (!nvn_fmt_to_mtl(fe->format, &base_pf, NULL) || !img_pool_writable_format((MTLPixelFormat)base_pf, NVN_TEXTURE_TARGET_2D)) continue;
        }
        imshape_key ik = {(uint64_t)(uintptr_t)fe->pool, fe->off};
        const imshape_bucket *bk = nvn_hm_get(&g_imshape_treg, &ik);
        if (!bk) continue;
        for (uint32_t bi = 0; bi < bk->n; bi++) {
            int tid = bk->ids[bi];
            if (tid < S.tex_base || tid >= g_ntreg) continue;
            const treg_t *r = &g_treg[tid];
            if (!r->ok || r->gone || r->t.d.format != fe->format || (r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || !image_shape(&r->t) || !img_pool_matches(r, b)) continue;
            id<MTLTexture> mt = r->view ? (__bridge id<MTLTexture>)r->view : tex_made(&r->t);
            if (!mt) continue;
            NvImageHeap *o = fam_owner(mt, NULL);
            if (!o || !o->compressed || (__bridge void *)o != fe->owner_id) continue;
            if (*ndecomp == *decomp_cap) { *decomp_cap = *decomp_cap ? *decomp_cap * 2 : 32; *decomp_ids = realloc_or_die(*decomp_ids, (size_t)*decomp_cap * sizeof **decomp_ids, "image pool family decompress"); }
            (*decomp_ids)[(*ndecomp)++] = tid;
            break;
        }
    }
    if (fams != fams_stack) free(fams);
}
static void iprep_run_decomp(const int *decomp_ids, int ndecomp) {
    for (int k = 0; k < ndecomp; k++) {
        int tid = decomp_ids[k];
        tex_t image = {0}; id<MTLTexture> mt = nil;
        os_unfair_lock_lock(&g_rmu);
        if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone) {
            image = g_treg[tid].t;
            mt = tex_made(&image);
            if (!mt && g_treg[tid].view && g_treg[tid].view_ser == treg_ep()) mt = (__bridge id<MTLTexture>)g_treg[tid].view;
        }
        os_unfair_lock_unlock(&g_rmu);
        if (mt) {
            MTLTextureUsage add = dm_sdk_ounce() ? (MTLTextureUsageShaderWrite | (pf_atomic(mt.pixelFormat) ? MTLTextureUsageShaderAtomic : 0)) : 0;
            fam_decompress(&image, mt, add);
        }
    }
}
static inline id<MTLTexture> nvn2_sw_treg_base(const treg_t *r) {
    id<MTLTexture> mt = tex_made(&r->t);
    if (!mt && r->view && r->view_ser == treg_ep()) mt = (__bridge id<MTLTexture>)r->view;
    while (mt.parentTexture) mt = mt.parentTexture;
    return mt;
}
static int nvn2_sw_treg_needs_upgrade(const treg_t *r, const nvn_rbind *b) {
    if (!r->ok || r->gone || (r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || r->t.d.target == NVN_TEXTURE_TARGET_BUFFER) return 0;
    if (!img_pool_matches(r, b)) return 0;
    // Never call tex_mtl_resolve here: unmaterialized CPU-backed textures stay lazy and receive ShaderWrite via the latch bit on first upload.
    id<MTLTexture> base = nvn2_sw_treg_base(r);
    if (!base || (base.usage & MTLTextureUsageShaderWrite)) return 0;
    if (!b->atom) {
        uint32_t base_pf = 0, view_pf = 0;
        if (!nvn_fmt_to_mtl(r->t.d.format, &base_pf, NULL)) return 0;
        if (r->has_v && r->v.set_format && !nvn_fmt_to_mtl(r->v.format, &view_pf, NULL)) return 0;
        MTLPixelFormat eff_pf = (MTLPixelFormat)(view_pf ? view_pf : base_pf);
        if (img_needs_class_view_pf(base.textureType, eff_pf, b->dpf) && !(base.usage & MTLTextureUsagePixelFormatView)) return 0;
    }
    return 1;
}
static void nvn2_sw_upgrade_ids(const int *ids, int nids, int *out_sa, int *out_fam) {
    if (nids <= 0) return;
    rp_end();
    int n_sa = 0, n_fam = 0;
    for (int k = 0; k < nids; k++) {
        int tid = ids[k];
        tex_t image = {0}; id<MTLTexture> base = nil;
        os_unfair_lock_lock(&g_rmu);
        if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone) {
            image = g_treg[tid].t;
            base = nvn2_sw_treg_base(&g_treg[tid]);
        }
        os_unfair_lock_unlock(&g_rmu);
        if (!base || (base.usage & MTLTextureUsageShaderWrite)) continue;
        MTLTextureUsage add = MTLTextureUsageShaderWrite | (pf_atomic(base.pixelFormat) ? MTLTextureUsageShaderAtomic : 0);
        if (fam_owner(base, NULL)) {
            fam_decompress(&image, base, add);
            n_fam++;
        } else {
            tex_upgrade(&image, base, add, base.pixelFormat);
            args_dirty_all();
            n_sa++;
        }
    }
    if (out_sa) *out_sa += n_sa;
    if (out_fam) *out_fam += n_fam;
}
// Upgrade any already-materialized GPU texture in g_alias matching this latched class (standalone or NvImageHeap, compressed or
// uncompressed) even if not registered in g_treg yet, so post-latch serials aliasing the same storage or joining the same family
// never receive un-upgraded storage or split a resolution-family heap.
typedef struct { alias_key ak; tex_t t; } nvn2_sw_alias_ent;
static void nvn2_sw_sweep_alias(const nvn_rbind *b, int *out_sa, int *out_fam) {
    __block nvn2_sw_alias_ent *ents = NULL;
    __block int nents = 0, cap = 0;
    NSMutableArray<id<MTLTexture>> *bases = [NSMutableArray new];
    NSMutableArray *owners = [NSMutableArray new];
    os_unfair_lock_lock(&g_smu);
    own_alias_each_locked(^(const alias_key *k, id shared) {
        if (![shared conformsToProtocol:@protocol(MTLTexture)]) return;
        if (k->d.target == NVN_TEXTURE_TARGET_BUFFER || k->d.samples > 1 || (k->d.flags & NVN_TEXTURE_FLAGS_VIDEO_DECODE) ||
            fmt_compressed(k->d.format) || fmt_depth(k->d.format)) return;
        int have = (int)ttype(k->d.target, MTLTextureType2D);
        if (have != b->dtt && !pool_bridge_pair(have, b->dtt)) return;
        id<MTLTexture> base = shared;
        while (base.parentTexture) base = base.parentTexture;
        if (base.isSparse || base.sampleCount > 1 || (base.usage & MTLTextureUsageShaderWrite)) return;
        MTLPixelFormat pf = base.pixelFormat;
        if (!img_pool_writable_format(pf, k->d.target)) return;
        if (b->atom) {
            if (pf != img_atomic_pf(b->dpf, b->atom)) return;
        } else if (img_needs_class_view_pf(base.textureType, pf, b->dpf) && !(base.usage & MTLTextureUsagePixelFormatView)) {
            return;
        }
        NvImageHeap *owner = objc_getAssociatedObject(base, &g_image_heap_owner_key);
        if (owner) {
            if ([owners indexOfObjectIdenticalTo:owner] != NSNotFound) return;
            [owners addObject:owner];
        } else if ([bases indexOfObjectIdenticalTo:base] != NSNotFound) {
            return;
        }
        if (nents == cap) {
            cap = cap ? cap * 2 : 32;
            ents = realloc_or_die(ents, (size_t)cap * sizeof *ents, "nvn2 lazy sw alias sweep");
        }
        nvn2_sw_alias_ent *e = &ents[nents++];
        memset(e, 0, sizeof *e);
        e->ak = *k;
        e->t.pool = (pool_t *)(uintptr_t)k->pool;
        e->t.off = k->off;
        e->t.d = k->d;
        if (e->t.pool && e->t.pool->mem) e->t.mem = (uint8_t *)e->t.pool->mem + k->off;
        nvn_tex_layout(&e->t.d, &e->t.L);
        [bases addObject:base];
    });
    os_unfair_lock_unlock(&g_smu);
    if (nents > 0) rp_end();
    int n_sa = 0, n_fam = 0;
    for (int i = 0; i < nents; i++) {
        id<MTLTexture> base = bases[(NSUInteger)i];
        if (base.usage & MTLTextureUsageShaderWrite) continue;
        id cur = own_alias_peek(&ents[i].ak);
        id<MTLTexture> cur_base = [cur conformsToProtocol:@protocol(MTLTexture)] ? cur : nil;
        while (cur_base.parentTexture) cur_base = cur_base.parentTexture;
        if (cur_base != base) continue;
        MTLTextureUsage add = MTLTextureUsageShaderWrite | (pf_atomic(base.pixelFormat) ? MTLTextureUsageShaderAtomic : 0);
        if (fam_owner(base, NULL)) {
            fam_decompress(&ents[i].t, base, add);
            n_fam++;
        } else {
            ents[i].t.pool = NULL;
            tex_upgrade(&ents[i].t, base, add, base.pixelFormat);
            args_dirty_all();
            n_sa++;
        }
    }
    free(ents);
    if (out_sa) *out_sa += n_sa;
    if (out_fam) *out_fam += n_fam;
}
static int nvn2_sw_latch_and_sweep(const nvn_rbind *b) {
    if (!dm_sdk_ounce() || !lazy_sw_on() || (!b->rw && !b->atom) || b->dtt == MTLTextureTypeTextureBuffer) return 0;
    int bit = nvn2_sw_class_bit(b->dtt, b->dpf, b->atom != 0);
    if (bit < 0) return 0;
    uint64_t mask = 1ull << bit;
    if (atomic_load_explicit(&g_nvn2_sw_latched_mask, memory_order_acquire) & mask) return 0;
    int *sweep_ids = NULL, sweep_n = 0, sweep_cap = 0;
    os_unfair_lock_lock(&g_rmu);
    if (atomic_fetch_or_explicit(&g_nvn2_sw_latched_mask, mask, memory_order_acq_rel) & mask) {
        os_unfair_lock_unlock(&g_rmu);
        return 0;
    }
    if (atomic_load_explicit(&g_nvn2_sw_unlatched_made, memory_order_acquire)) {
        for (int tid = 0; tid < g_ntreg; tid++) {
            if (!nvn2_sw_treg_needs_upgrade(&g_treg[tid], b)) continue;
            if (sweep_n == sweep_cap) {
                sweep_cap = sweep_cap ? sweep_cap * 2 : 32;
                sweep_ids = realloc_or_die(sweep_ids, (size_t)sweep_cap * sizeof *sweep_ids, "nvn2 lazy sw latch sweep");
            }
            sweep_ids[sweep_n++] = tid;
        }
    }
    os_unfair_lock_unlock(&g_rmu);
    int n_sa = 0, n_fam = 0;
    nvn2_sw_upgrade_ids(sweep_ids, sweep_n, &n_sa, &n_fam);
    if (atomic_load_explicit(&g_nvn2_sw_unlatched_made, memory_order_acquire)) nvn2_sw_sweep_alias(b, &n_sa, &n_fam);
    free(sweep_ids);
    MLOG("DM_NVN_LAZY_SW: latched class (dtt=%d dpf=%d atom=%d); swept %d materialized tex (%d standalone, %d family)",
         b->dtt, b->dpf, b->atom != 0, sweep_n, n_sa, n_fam);
    return 1;
}
static void image_prepare_shader(NvShader *sh, int st) {
    if (!sh) return;
    static int *prep_ids; static int prep_cap;
    static int *decomp_ids; static int decomp_cap;
    static int *upgrade_ids; static int upgrade_cap;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        if (!b->rw && !b->atom) continue;
        if (b->kind == NVN_RB_IMGP) {
            int latched_now = nvn2_sw_latch_and_sweep(b);
            int lazy_check = dm_sdk_ounce() && lazy_sw_on() && b->dtt != MTLTextureTypeTextureBuffer && atomic_load_explicit(&g_nvn2_sw_unlatched_made, memory_order_acquire);
            int nprep = 0, ndecomp = 0, nupgrade = 0;
            os_unfair_lock_lock(&g_rmu);
            img_pool_note_bound(st);
            uint64_t rg = atomic_load(&g_reg_gen), sg = atomic_load(&g_ser_gen), sg_live = atomic_load(&g_ser_live_gen);
            uint64_t need_rg = g_sub_reg_gen ? g_sub_reg_gen : rg;
            uint64_t need_sg = g_sub_ser_gen ? g_sub_ser_gen : sg;
            uint64_t gws_cg = atomic_load_explicit(&g_gws_clear_gen, memory_order_acquire);
            uint64_t spg = nvn_sparse_gen();
            uint64_t bcp_gen = atomic_load_explicit(&g_bcp_pair_gen, memory_order_acquire);
            img_prep_ent *pe = NULL;
            for (int j = 0; j < IMG_POOLS; j++) if (g_iprep[j].valid && g_iprep[j].dtt == b->dtt && g_iprep[j].dpf == b->dpf && g_iprep[j].atom == b->atom && g_iprep[j].base == S.tex_base) { pe = &g_iprep[j]; break; }
            if (pe && pe->rg >= need_rg && pe->sg >= need_sg && pe->sg_live == sg_live && pe->gws_cg == gws_cg && pe->spg == spg && pe->bcp_gen == bcp_gen) {
                for (int k = 0; k < pe->nbcp; k++) {
                    if (nprep == prep_cap) { prep_cap = prep_cap ? prep_cap * 2 : 64; prep_ids = realloc_or_die(prep_ids, (size_t)prep_cap * sizeof *prep_ids, "image pool prepare"); }
                    prep_ids[nprep++] = pe->bcp_ids[k];
                }
                iprep_collect_comp_fams(b, &decomp_ids, &decomp_cap, &ndecomp);
                os_unfair_lock_unlock(&g_rmu);
                for (int k = 0; k < nprep; k++) image_prepare_one(prep_ids[k], b, 1);
                iprep_run_decomp(decomp_ids, ndecomp);
                continue;
            }
            // Incremental update: when only a bounded number of registrations or storage changes happened (and no new BC-alias pair),
            // prepare only the changed IDs from REG_LOG / SER_LOG, and handle g_gws_clear_gen / nvn_sparse_gen using the compact per-class lists
            // instead of re-walking all registered IMAGE textures (Assassin's Creed Shadows: ~69,000 IMAGE IDs).
            int incremental_ok = 0;
            if (pe && pe->bcp_gen == bcp_gen && rg - pe->rg < REG_LOG && sg - pe->sg < SER_LOG) {
                static int *delta; static size_t dcap; size_t nd = 0; int known = 1, pools = 0;
                #define IPREP_DELTA(x) do { if (nd == dcap) { dcap = dcap ? dcap * 2 : 128; delta = realloc_or_die(delta, dcap * sizeof *delta, "image pool prepare delta"); } delta[nd++] = (x); } while (0)
                for (uint64_t g = pe->rg + 1; g <= rg && known; g++) {
                    int nid_, nsamp; known = reg_read(g, &nid_, &nsamp);
                    if (!known) break;
                    if (nsamp == REG_POOL) pools = 1;
                    else if (nsamp == 0) IPREP_DELTA(nid_);
                }
                if (known && pe->sg != sg) {
                    for (uint64_t g = pe->sg + 1; g <= sg && known; g++) {
                        uint64_t serial = 0; known = own_note_at(g, &serial);
                        if (known && serial) for (int k = (int)(uintptr_t)nvn_hm_get(&g_treg_serial, &serial); k && nd < POOL_IDS_MAX; k = g_treg[k - 1].next) IPREP_DELTA(k - 1);
                    }
                }
                if (known && pools) {
                    img_pool_explicit_ids();
                    for (int k = 0; k < g_ipool_img_ndead && nd < POOL_IDS_MAX; k++) IPREP_DELTA(g_ipool_img_dead_ids[k]);
                }
                #undef IPREP_DELTA
                if (known && nd < POOL_IDS_MAX) {
                    incremental_ok = 1;
                    for (int k = 0; k < pe->nbcp; k++) {
                        if (nprep == prep_cap) { prep_cap = prep_cap ? prep_cap * 2 : 64; prep_ids = realloc_or_die(prep_ids, (size_t)prep_cap * sizeof *prep_ids, "image pool prepare"); }
                        prep_ids[nprep++] = pe->bcp_ids[k];
                    }
                    if (pe->gws_cg != gws_cg || pe->spg != spg) img_pool_explicit_ids();
                    if (pe->gws_cg != gws_cg) {
                        for (int k = 0; k < g_ipool_img_ngws; k++) {
                            int tid = g_ipool_img_gws_ids[k];
                            if (tid < S.tex_base || tid >= g_ntreg) continue;
                            const treg_t *r = &g_treg[tid];
                            if (!r->ok || r->gone || !(r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || !img_pool_matches(r, b)) continue;
                            if (!r->t.pool || (r->t.pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL))) continue;
                            tex_t img = r->t; img.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
                            mtl_tex_gpu_written(&img);
                        }
                    }
                    if (pe->spg != spg) {
                        for (int k = 0; k < g_ipool_img_nsp; k++) {
                            int tid = g_ipool_img_sp_ids[k];
                            if (tid < S.tex_base || tid >= g_ntreg) continue;
                            const treg_t *r = &g_treg[tid];
                            if (!r->ok || r->gone || !(r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || r->t.d.target == NVN_TEXTURE_TARGET_BUFFER || !img_pool_matches(r, b)) continue;
                            if (!r->t.pool || !nvn_sparse_pool(r->t.pool)) continue;
                            if (nprep == prep_cap) { prep_cap = prep_cap ? prep_cap * 2 : 64; prep_ids = realloc_or_die(prep_ids, (size_t)prep_cap * sizeof *prep_ids, "image pool prepare"); }
                            prep_ids[nprep++] = tid;
                        }
                    }
                    for (size_t k = 0; k < nd; k++) {
                        int tid = delta[k];
                        if (tid < S.tex_base || tid >= g_ntreg) continue;
                        const treg_t *r = &g_treg[tid];
                        if (!r->ok || r->gone) continue;
                        if (!(r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE)) {
                            // Pre-latch texture registered into g_treg after latch: upgrade materialized storage lazily without resolving unmaterialized CPU textures.
                            if (lazy_check && nvn2_sw_treg_needs_upgrade(r, b)) {
                                if (nupgrade == upgrade_cap) { upgrade_cap = upgrade_cap ? upgrade_cap * 2 : 32; upgrade_ids = realloc_or_die(upgrade_ids, (size_t)upgrade_cap * sizeof *upgrade_ids, "nvn2 lazy sw delta upgrade"); }
                                upgrade_ids[nupgrade++] = tid;
                            }
                            continue;
                        }
                        if (!img_pool_matches(r, b)) continue;
                        if (r->t.d.target == NVN_TEXTURE_TARGET_BUFFER) { mtl_tex_gpu_written(&r->t); continue; }
                        if (nprep == prep_cap) { prep_cap = prep_cap ? prep_cap * 2 : 64; prep_ids = realloc_or_die(prep_ids, (size_t)prep_cap * sizeof *prep_ids, "image pool prepare"); }
                        prep_ids[nprep++] = tid;
                        tex_t bcp_o;
                        if (bcp_gen && bcp_img_pool_match(r, b) && bcp_find(&r->t, &bcp_o)) iprep_bcp_add(pe, tid);
                    }
                    iprep_collect_comp_fams(b, &decomp_ids, &decomp_cap, &ndecomp);
                }
            }
            if (!incremental_ok) {
                img_pool_explicit_ids();
                if (!pe) { pe = &g_iprep[g_iprep_next++ % IMG_POOLS]; pe->valid = 1; }
                pe->dtt = b->dtt; pe->dpf = b->dpf; pe->atom = b->atom; pe->base = S.tex_base; pe->nbcp = 0;
                for (int k = 0; k < g_ipool_img_nids; k++) {
                    int tid = g_ipool_img_ids[k];
                    if (tid < S.tex_base || tid >= g_ntreg) continue;
                    const treg_t *r = &g_treg[tid];
                    // A GPU-selected ordinary descriptor already has the usage its format allows. The ID alone cannot mark its guest storage GPU-written.
                    if (!r->ok || r->gone || !(r->t.d.flags & NVN_TEXTURE_FLAGS_IMAGE) || !img_pool_matches(r, b)) continue;
                    // Buffer textures already get full ShaderWrite/ShaderAtomic usage at creation (tbuf_usage) and never use compressed image heaps,
                    // compressed-alias pairs, or atomic format aliasing; skip eager materialization (which also crowds g_ghost for retired descriptors).
                    if (r->t.d.target == NVN_TEXTURE_TARGET_BUFFER) { mtl_tex_gpu_written(&r->t); continue; }
                    if (nprep == prep_cap) { prep_cap = prep_cap ? prep_cap * 2 : 64; prep_ids = realloc_or_die(prep_ids, (size_t)prep_cap * sizeof *prep_ids, "image pool prepare"); }
                    prep_ids[nprep++] = tid;
                    tex_t bcp_o;
                    if (bcp_gen && bcp_img_pool_match(r, b) && bcp_find(&r->t, &bcp_o)) iprep_bcp_add(pe, tid);
                }
                if (lazy_check && !latched_now) {
                    img_pool_ids();
                    for (int k = 0; k < g_ipool_nids; k++) {
                        int tid = g_ipool_ids[k];
                        if (tid < S.tex_base || tid >= g_ntreg) continue;
                        if (!nvn2_sw_treg_needs_upgrade(&g_treg[tid], b)) continue;
                        if (nupgrade == upgrade_cap) { upgrade_cap = upgrade_cap ? upgrade_cap * 2 : 32; upgrade_ids = realloc_or_die(upgrade_ids, (size_t)upgrade_cap * sizeof *upgrade_ids, "nvn2 lazy sw rebuild upgrade"); }
                        upgrade_ids[nupgrade++] = tid;
                    }
                }
                iprep_collect_comp_fams(b, &decomp_ids, &decomp_cap, &ndecomp);
            }
            os_unfair_lock_unlock(&g_rmu);
            uint64_t sg_before = atomic_load(&g_ser_gen);
            uint64_t sg_live_before = atomic_load(&g_ser_live_gen);
            nvn2_sw_upgrade_ids(upgrade_ids, nupgrade, NULL, NULL);
            for (int k = 0; k < nprep; k++) image_prepare_one(prep_ids[k], b, 1);
            iprep_run_decomp(decomp_ids, ndecomp);
            pe->rg = rg; pe->sg = (sg_before == sg) ? atomic_load(&g_ser_gen) : sg;
            pe->sg_live = (sg_live_before == sg_live) ? atomic_load(&g_ser_live_gen) : sg_live;
            pe->gws_cg = gws_cg; pe->spg = spg; pe->bcp_gen = bcp_gen;
            continue;
        }
        if (b->kind != NVN_RB_IMGU && b->kind != NVN_RB_IMGQ && (b->kind != NVN_RB_IMG || b->reg >= 32)) continue;
        int tid = b->kind == NVN_RB_IMGU ? ubo_tex_id(ubo_handle(st, b->reg, b->off)) : b->kind == NVN_RB_IMGQ ? ubo_tex_id(push_handle(st, b->off)) : bound_tex_id(bound_img(st, b->reg));
        uint64_t ser = image_prepare_one(tid, b, 0);
        if (st == 5 && ser) fb_snap_invalidate(ser);
    }
}
static void image_prepare(__unsafe_unretained NvProg *pr, unsigned stages) {
    if (!pr) return;
    if (!pr->c_img) { int any = 0;   // no written or atomic image slot in any stage: nothing to resolve, every draw
        for (int st = 0; st < 6 && !any; st++) { __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
            for (int i = 0; i < sh->rf.nb; i++) { const nvn_rbind *b = &sh->rf.b[i]; if (((b->kind == NVN_RB_IMG && b->reg < 32) || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP) && (b->rw || b->atom)) { any = 1; break; } } }
        pr->c_img = (int8_t)(any + 1); }
    if (pr->c_img == 1) return;
    for (int st = 0; st < 6; st++) {
        if (!(stages & (1u << st))) continue;
        NvShader *sh = pr->sh[st]; if (!sh) continue;
        image_prepare_shader(sh, st);
    }
}
// Image atomics run natively on the image's own texture (dmsh_atomic.py), so they and every other access of the image see the same texels: a block-linear image's Metal texture as
// much as a linear one's pool memory. They used to go through a raw pointer beside the texture, which for a block-linear image (a deswizzled copy) could only be a scratch buffer
// nothing read, and a 3D image's did not compile. Metal allows texture atomics only on an R32Uint / R32Sint texture made with the shader-atomic usage (img_usage); any other
// texture in an atomic slot is replaced by an atomic-capable write sink, logged red, rather than left to the GPU's undefined behaviour
static id<MTLTexture> dummy_img_atomic(int dtt, int dpf, int wide) {   // wide: a 64-bit atomic's sink (RG32Uint; nvn_rbind atom 2)
    static __strong id<MTLTexture> cache[8][3];
    int s = wide && dev_atomic64() ? 2 : dpf == NVN_DPF_SINT; id<MTLTexture> t = cache[dtt & 7][s]; if (t) return t;
    MTLPixelFormat pf = s == 2 ? MTLPixelFormatRG32Uint : s ? MTLPixelFormatR32Sint : MTLPixelFormatR32Uint;
    MTLTextureUsage u = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageShaderAtomic;
    if ((MTLTextureType)dtt == MTLTextureTypeTextureBuffer) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:pf width:16 resourceOptions:MTLResourceStorageModePrivate usage:u];
        id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModePrivate]; res_add(b);
        t = [b newTextureWithDescriptor:d offset:0 bytesPerRow:256];
    } else {
        MTLTextureDescriptor *d = [MTLTextureDescriptor new];
        d.textureType = (MTLTextureType)dtt; d.pixelFormat = pf; d.width = d.height = d.depth = 1; d.storageMode = MTLStorageModePrivate; d.usage = u;
        t = [g_dev newTextureWithDescriptor:d];
    }
    cache[dtt & 7][s] = t; res_add(t); return t;
}
static int img_atomic_ok(id<MTLTexture> t, const nvn_rbind *b) {
    id<MTLTexture> base = t; while (base.parentTexture) base = base.parentTexture;   // a view of a view: a descriptor of R32 over a texture moved to R32 storage has its colour view as parent (tex_upgrade)
    int fmt = b->atom == 2 ? t.pixelFormat == MTLPixelFormatRG32Uint && dev_atomic64() : pf_r32i(t.pixelFormat);   // atom 2: 64-bit atomics (texture2d<ulong>), see pf_atomic
    return fmt && tex_atomic_capable(base) && t.textureType == (MTLTextureType)b->dtt && t.sampleCount == 1;
}
// Snapshot substitution for same-pass feedback sampling (registered by fb_prepare, used by encode_args; see the notes before draw)
enum { FB_SUB_MAX = 16 };
static uint64_t g_draw_seq, g_fb_seq, g_fb_count; static int g_fb_n; static uint8_t g_fb_stages, g_fb_rebind;
static __unsafe_unretained id<MTLTexture> g_fb_src[FB_SUB_MAX]; static __strong id<MTLTexture> g_fb_use[FB_SUB_MAX]; static uint64_t g_fb_rid[FB_SUB_MAX]; static uint8_t g_fb_dtt[FB_SUB_MAX];
// Tables with their depth attachment views replaced, prepared before the draw opens its pass.
enum { FB_POOL_TABLES = 8 };
static struct {
    __strong id<MTLBuffer> buf;
    int dtt, dpf;
} g_fb_pool_table[FB_POOL_TABLES];
static int g_fb_pool_nt;
static uint64_t g_fb_pool_seq;
static __strong id<MTLTexture> g_fb_pool_snapshot, g_fb_pool_root;
static __strong NSMutableDictionary<NSNumber *, id<MTLTexture>> *g_fb_pool_views;
static uint64_t g_fb_pool_ser, g_fb_pool_bar, g_fb_pool_sub, g_fb_pool_reg, g_fb_pool_storage, g_fb_pool_storage_live, g_fb_pool_gen;
static uint64_t g_fb_pool_dw_seq = 1, g_fb_pool_snap_dw_seq;   // depth writes to g_fb_pool_root (or placement-heap alias) vs last snapshot
static int g_fb_pool_base, g_fb_pool_copied;
static inline void fb_pool_note_depth_write(id<MTLTexture> t) {
    if (!g_fb_pool_root || !t) return;
    id<MTLTexture> r = t;
    while (r.parentTexture) r = r.parentTexture;
    if (r == g_fb_pool_root || (r != g_fb_pool_snapshot && r.heap && g_fb_pool_root.heap && r.heap == g_fb_pool_root.heap && r.heap.type == MTLHeapTypePlacement))
        g_fb_pool_dw_seq++;
}
static id<MTLBuffer> fb_pool_table(const nvn_rbind *b) {
    if (g_fb_pool_seq && g_fb_pool_seq == g_draw_seq)
        for (int i = 0; i < g_fb_pool_nt; i++)
            if (g_fb_pool_table[i].dtt == b->dtt && g_fb_pool_table[i].dpf == b->dpf) return g_fb_pool_table[i].buf;
    return nil;
}
static inline int fb_snapshot_slot(int stage, id<MTLTexture> texture, uint8_t dtt) {
    if ((unsigned)stage < 5 && (g_fb_stages >> stage & 1u) && g_fb_n && g_fb_seq == g_draw_seq)
        for (int i = 0; i < g_fb_n; i++) if (g_fb_src[i] == texture && (g_fb_dtt[i] == 0xff || g_fb_dtt[i] == dtt)) return i;
    return -1;
}
// Called with g_rmu held after img_binding found a real texture. If the shader reinterprets the registered pixel class, keep its normal image binding.
static int fb_image_view(int tid, const nvn_rbind *b, id<MTLTexture> t) {
    __unsafe_unretained id<MTLTexture> registered = (__bridge id<MTLTexture>)g_treg[tid].view;
    return b->dtt == MTLTextureType2D && t.textureType == MTLTextureType2D && t.mipmapLevelCount == 1 &&
           (b->dpf == NVN_DPF_FLOAT || mtl_pf_dpf(registered.pixelFormat) == b->dpf);
}
static uint64_t g_args_reg_seen, g_args_dirty_seen, g_args_ser_seen, g_args_ser_live_seen, g_args_sparse_seen;
// A reused block holds resource IDs: it is stale after a registration change, a guest write, or a serial's Metal object replaced (g_ser_live_gen: an upgraded or re-uploaded packaged texture,
// an alias taken or evicted) with the same program and bindings (MacNativeGames e49aa55). Concurrent texture finalizations (own_note_retire) defer their views behind g_fence + 1 and are
// gated by g_sub_ser_gen at submission boundaries so they do not invalidate an in-flight submission's argument blocks.
static inline __attribute__((always_inline)) void args_sync_dirty(void) {
    uint64_t reg = g_sub_reg_gen ? g_sub_reg_gen : atomic_load_explicit(&g_reg_gen, memory_order_relaxed);
    uint64_t dirty = nvn_dirty_now();
    uint64_t ser = g_sub_ser_gen ? g_sub_ser_gen : atomic_load_explicit(&g_ser_gen, memory_order_relaxed);
    uint64_t ser_live = atomic_load_explicit(&g_ser_live_gen, memory_order_relaxed);
    uint64_t sparse = nvn_sparse_gen();
    if (__builtin_expect(reg != g_args_reg_seen || dirty != g_args_dirty_seen || ser != g_args_ser_seen || ser_live != g_args_ser_live_seen || sparse != g_args_sparse_seen, 0)) {
        atomic_thread_fence(memory_order_acquire);
        g_args_reg_seen = reg; g_args_dirty_seen = dirty; g_args_ser_seen = ser; g_args_ser_live_seen = ser_live; g_args_sparse_seen = sparse; args_dirty_all();
    }
}
static int g_args_hull;   // nonzero: stage 3 is a hull shader run as a kernel (nvn_tess.inc), not a task shader: its arguments go to the compute table
static int g_args_geo_only;   // geo_mesh_encode: only g_geo_bind / UBO / SSBO changed since the shader's last block (encode_args_full patches it)
static int g_args_sblen_keep;   // force live sblen allocation when a pipeline keeps length-table tests (merged geo-mesh partner with sb_live != 0, or face-split FSP_MARK with sb_checked = 255)
static NSUInteger g_args_mesh;   // nonzero: geometry-stage arguments go to this slot of the vertex table, which the mesh stage shares (geo_mesh_draw)
static inline __attribute__((always_inline)) void bind_args(__unsafe_unretained id<MTLCommandEncoder> en, int nvn_stage, int metal_vertex, __unsafe_unretained id<MTLBuffer> ab, uint64_t gpu, size_t off, NSUInteger ai) {
    if (g_args_mesh && nvn_stage == 2) { enc_r_vbuf((id<MTL4RenderCommandEncoder>)en, g_args_mesh, gpu); return; }
    if (nvn_stage == 3 && !g_args_hull) { za_check(gpu, "object table slot", (long)ai); if (rec_on()) rec_table_op(RO_T_ADDR, g_ot, gpu, ai); else [g_ot setAddress:gpu atIndex:ai]; return; }   // a task shader: the object stage's table (mesh_tasks_draw)
    if (nvn_stage == 5 || nvn_stage == NVN_RT_RESOURCE_STAGE || nvn_stage == 2 || nvn_stage == 3) enc_c_args((id<MTLComputeCommandEncoder>)en, gpu, ai);
    else enc_r_args((id<MTL4RenderCommandEncoder>)en, metal_vertex ? MTLRenderStageVertex : MTLRenderStageFragment, gpu, ai);
}
// Static constant buffers of route B: the Ryujinx support_buffer (layout in Ryujinx.Graphics.Shader/SupportBuffer.cs: alpha_test u32, is_bgra u32[8],
// viewport_inverse f4, viewport_size f4, frag_scale_count i32, render_scale f32[73]..., each field aligned to 16 bytes) and the all-0 driver constant segment (64 KB = the upper bound declared by shaders)
static id<MTLBuffer> support_buf(void) {
    static __strong id<MTLBuffer> b; if (b) return b;
    b = [g_dev newBufferWithLength:65536 options:MTLResourceStorageModeShared]; res_add(b);   // All 0 when newly created
    const int render_scale_off = 192;   // Measured MSL layout: alpha_test 0, is_bgra[8] 16, viewport_inverse 144, viewport_size 160, frag_scale_count 176, render_scale float4[73] 192 (take .x)
    for (int i = 0; i < 73; i++) *(float *)((uint8_t *)b.contents + render_scale_off + 16 * i) = 1.0f;
    return b;
}
static uint64_t support_gpu(void) { static uint64_t gpu; if (!gpu) gpu = support_buf().gpuAddress; return gpu; }
// Raw global memory (binding kind DMSH_KIND_GMEM_MAP): a shader that loads or stores at an address it read from memory, which the translator could tie to no storage buffer
// (Ryujinx GlobalToStorage.TryGenerateRawStorageOp), finds the pool holding the address in this table and goes through a pointer to the pool's GPU address. Donkey Kong Bananza: gsys's
// vertex shader writes {count 0, instances 1} into each indirect draw record whose address its storage buffer lists, every frame before the terrain's culling refills them; with the
// stores dropped, the terrain's walls and floor were never drawn (instance count 0) and the counts grew frame after frame.
// Layout (dmsh_abi.h DMSH_GMEM_MAP_*): sorted by start, entry 0 empty, then the pools as disjoint ranges (a pool overlapping an earlier one keeps only its part past that one's end: every
// pool wraps the guest's own pages, so any pool holding an address gives its GPU address), unused entries starting at ~0. Rebuilt when the pools change; the replaced table stays resident
// in g_gmem_pool behind its fence and is reused once g_fb_done passes it (after GPU completion and any gml_read/gml_writeback callbacks), avoiding multi-megabyte buffer allocations and
// residency-set commits on every streaming pool change, and released after ARENA_IDLE submissions unused or immediately under memory pressure (mem_trim). Only pools something gave an
// address in are listed (mtl_pool_addressed), each made resident, as the shader may reach any of them
static id<MTLBuffer> g_gmem_buf, g_gmem_zero_buf; static uint64_t g_gmem_gen; static int g_gmem_n;
static NvArena *g_gmem_cur;
static NSMutableArray<NvArena *> *g_gmem_pool;
static _Atomic uint64_t g_gmem_pool_bytes;
static uint64_t gmem_pool_trim(uint64_t idle, unsigned *n_out) {
    uint64_t done = atomic_load_explicit(&g_fb_done, memory_order_acquire), freed = 0; unsigned n = 0;
    for (NSUInteger i = g_gmem_pool.count; i-- > 0;) {
        NvArena *a = g_gmem_pool[i];
        if (a->fence <= done && g_fence >= a->fence + idle) {
            res_remove(a->buf);
            atomic_fetch_sub_explicit(&g_gmem_pool_bytes, a->len, memory_order_relaxed);
            freed += a->len; n++;
            [g_gmem_pool removeObjectAtIndex:i];
        }
    }
    if (n_out) *n_out = n;
    return freed;
}
static id<MTLBuffer> gmem_map_ex(int commit_res) {
    if (commit_res && big_can_drain_now()) big_prepare_gmem();
    uint64_t gen = atomic_load(&g_pool_gen);
    if (g_gmem_buf && g_gmem_gen == gen) return g_gmem_buf;
    if (!g_gmem_zero_buf) {
        g_gmem_zero_buf = [g_dev newBufferWithLength:NVN_GMEM_ZERO_BANK_BYTES options:MTLResourceStorageModeShared];
        if (!g_gmem_zero_buf) MDIE("raw global memory: out of memory for zero bank");
        memset(g_gmem_zero_buf.contents, 0, NVN_GMEM_ZERO_BANK_BYTES);
        res_add(g_gmem_zero_buf);
    }
    static uint8_t *g_gmem_t;
    static int g_gmem_t_hi;
    static nvn_gmem_range_t *g_gmem_raw_rng, *g_gmem_rng;
    static int g_gmem_rng_cap;
    size_t ent_bytes = (size_t)DMSH_GMEM_MAP_ENTRIES * DMSH_GMEM_MAP_ENTRY;
    if (!g_gmem_t) {
        g_gmem_t = calloc(1, ent_bytes);
        if (!g_gmem_t) MDIE("raw global memory: out of memory for pool table entries");
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) memset(g_gmem_t + (size_t)k * DMSH_GMEM_MAP_ENTRY, 0xff, 8);
        g_gmem_t_hi = 1;
    }
    uint8_t *t = g_gmem_t;
    int n = 1, over = 0; uint64_t end = 0;
    os_unfair_lock_lock(&g_mu);
    g_gmem_active = 1;
    for (int k = 0; k < g_nbig; k++) if (!g_big[k].full && addr_meets(g_big[k].lo, g_big[k].hi)) big_full_locked(&g_big[k], "raw global memory's pool table");   // the pool table reaches all of a large pool
    gen = atomic_load(&g_pool_gen); pidx_sort();
    NSMutableArray<id<MTLBuffer>> *gone = nil;
    for (int k = 0; k < g_npool; k++) {
        pool_ent *p = &g_pools[g_pidx[k]];
        if (p->reach == REACH_SPAN && !p->res) continue;   // emit already-resident REACH_SPANs so interior base segments are not double-wired
        if (!addr_meets(p->lo, p->hi)) continue;
        // A sparse virtual segment or ordinary pool covered by live block-linear textures, or a dedicated SHADER_CODE pool
        // with shader programs placed by nvnProgramSetShaders and no GPU data use, needs no zero-copy buffer in gmem_map.
        if (pool_gmem_skippable_locked(p)) {
            if (p->ngsubs) { if (!gone) gone = [NSMutableArray array]; pool_drop_gsubs_locked(p, gone); }
            p->gmem_skip = 1;
            continue;
        }
        p->gmem_skip = 0;
        uint64_t lo = MAX((uint64_t)p->lo, end), hi = p->hi;
        if (lo >= hi) continue;
        if (!gone) gone = [NSMutableArray array];
        if (pool_gmem_prepare_carve_locked(p, gone)) {
            for (int j = 0; j < p->ngsubs; j++) {
                const pool_gsub *s = &p->gsubs[j];
                uint64_t slo = MAX((uint64_t)s->lo, end), shi = s->hi;
                if (slo >= shi) continue;
                uint64_t delta = s->gpu - s->base;
                while (slo < shi) {
                    if (n == DMSH_GMEM_MAP_ENTRIES) { over++; break; }
                    uint64_t sub_hi = shi;
                    uint64_t next4g = ((slo >> 32) + 1) << 32;
                    if (next4g > slo && next4g < sub_hi) sub_hi = next4g;
                    if (sub_hi - slo > UINT32_MAX) sub_hi = slo + (1ull << 31);
                    uint8_t *entry = t + (size_t)n++ * DMSH_GMEM_MAP_ENTRY;
                    uint64_t e[4] = {slo, sub_hi, delta, (uint64_t)(uint32_t)(sub_hi - slo) << 32};
                    memcpy(entry, e, sizeof e);
                    slo = sub_hi;
                }
                if (slo > end) end = slo;
            }
            continue;
        }
        if (!p->res) { pool_materialize(p); res_add(p->buf); p->res = 1; g_pool_res_n++; }
        uint64_t delta = p->gpu - p->base;
        // Split ranges that cross a 4 GiB boundary (or span a full 4 GiB) into 4 GiB-aligned / 2 GiB sub-ranges so every entry carries a non-zero 32-bit span
        while (lo < hi) {
            if (n == DMSH_GMEM_MAP_ENTRIES) { over++; break; }
            uint64_t sub_hi = hi;
            uint64_t next4g = ((lo >> 32) + 1) << 32;
            if (next4g > lo && next4g < sub_hi) sub_hi = next4g;
            if (sub_hi - lo > UINT32_MAX) sub_hi = lo + (1ull << 31);
            uint8_t *entry = t + (size_t)n++ * DMSH_GMEM_MAP_ENTRY;
            uint64_t e[4] = {lo, sub_hi, delta, (uint64_t)(uint32_t)(sub_hi - lo) << 32};
            memcpy(entry, e, sizeof e);
            lo = sub_hi;
        }
        if (lo > end) end = lo;
    }
    if (gone && gone.count) pool_gone_release(gone);
    os_unfair_lock_unlock(&g_mu);
    for (int k = n; k < g_gmem_t_hi; k++) {
        uint64_t z[4] = {~0ull, 0, 0, 0};
        memcpy(t + (size_t)k * DMSH_GMEM_MAP_ENTRY, z, sizeof z);
    }
    g_gmem_t_hi = n;
    // Avoid rebuilding the table and touching the residency set when g_pool_gen advanced only for
    // unaddressed or texture-only (gmem_skip) pools and the table entries did not change.
    if (g_gmem_buf && n == g_gmem_n && memcmp(t, g_gmem_buf.contents, (size_t)n * DMSH_GMEM_MAP_ENTRY) == 0) {
        g_gmem_gen = gen;
        return g_gmem_buf;
    }
    // Build the unified 2-level (1 MiB L1 / 4 KiB L2, 128-bit {delta, hi|(map_idx<<48)} leaves) directory right after
    // the 12-word header at DMSH_GMEM_HDR_WORD. If the pool VA span exceeds 1 TiB, append the 4-level (9+9+9+9) radix
    // fallback after the minimal L1/L2 tail so all 48-bit addresses (0..256 TiB) stay sound.
    if (n - 1 > g_gmem_rng_cap) {
        int ncap = g_gmem_rng_cap ? g_gmem_rng_cap * 2 : 512;
        while (ncap < n - 1) ncap *= 2;
        g_gmem_raw_rng = realloc_or_die(g_gmem_raw_rng, (size_t)ncap * sizeof *g_gmem_raw_rng, "raw global memory unified ranges");
        g_gmem_rng = realloc_or_die(g_gmem_rng, (size_t)ncap * sizeof *g_gmem_rng, "raw global memory coalesced ranges");
        g_gmem_rng_cap = ncap;
    }
    nvn_gmem_range_t *raw_rng = g_gmem_raw_rng, *rng = g_gmem_rng;
    for (int k = 1; k < n; k++) {
        uint64_t e[3];
        memcpy(e, t + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof e);
        raw_rng[k - 1] = (nvn_gmem_range_t){e[0], e[1], e[2], (uint32_t)k};
    }
    size_t nr = (n > 1) ? nvn_gmem_coalesce(raw_rng, (size_t)(n - 1), rng) : 0;
    const uint32_t tail_word_off = (uint32_t)(DMSH_GMEM_HDR_WORD + DMSH_GMEM_HDR_WORDS);
    nvn_gmem_plan_t plan;
    nvn_gmem_plan(rng, nr, tail_word_off, &plan);
    atomic_store_explicit(&g_gmem_need_radix, plan.need_radix != 0, memory_order_relaxed);
    uint32_t *rad = NULL; size_t rlen = 0; uint32_t radix_word_off = 0;
    if (plan.need_radix) {
        radix_word_off = tail_word_off + (uint32_t)plan.total_words;
        rad = nvn_gmem_radix_build(t, n, radix_word_off, &rlen);
        if (!rad) MDIE("raw global memory: out of memory for wide-VA radix fallback");
    }
    size_t hdr_bytes = (size_t)DMSH_GMEM_HDR_WORDS * sizeof(uint32_t);
    size_t tail_bytes = plan.total_words * sizeof(uint32_t);
    size_t rad_bytes = rlen * sizeof(uint32_t);
    size_t need = ent_bytes + hdr_bytes + tail_bytes + rad_bytes;
    if (!g_gmem_pool) g_gmem_pool = [NSMutableArray array];
    uint64_t fb_done = atomic_load_explicit(&g_fb_done, memory_order_acquire);
    NvArena *a = nil;
    for (NvArena *it in g_gmem_pool) {
        if (it->fence <= fb_done && it->len >= need && (!a || it->len < a->len || (it->len == a->len && it->fence > a->fence))) a = it;
    }
    if (a) {
        [g_gmem_pool removeObjectIdenticalTo:a];
        atomic_fetch_sub_explicit(&g_gmem_pool_bytes, a->len, memory_order_relaxed);
    } else {
        // Quantize table allocations to 1 MiB and drop smaller completed tables so streaming growth does not strand obsolete sizes in g_gmem_pool.
        size_t alloc_len = (need + (1ull << 20) - 1) & ~((1ull << 20) - 1);
        for (NSUInteger i = g_gmem_pool.count; i-- > 0;) {
            NvArena *old = g_gmem_pool[i];
            if (old->fence <= fb_done && old->len < alloc_len) {
                res_remove(old->buf);
                atomic_fetch_sub_explicit(&g_gmem_pool_bytes, old->len, memory_order_relaxed);
                [g_gmem_pool removeObjectAtIndex:i];
            }
        }
        a = [NvArena new];
        a->buf = [g_dev newBufferWithLength:alloc_len options:MTLResourceStorageModeShared];
        if (!a->buf) MDIE("raw global memory: out of memory for pool table buffer");
        a->gpu = a->buf.gpuAddress; a->len = a->buf.length; a->used = DMSH_GMEM_MAP_ENTRIES;
        res_add(a->buf);
    }
    id<MTLBuffer> b = a->buf;
    int copy_n = MAX(n, (int)a->used);
    memcpy(b.contents, t, (size_t)copy_n * DMSH_GMEM_MAP_ENTRY);
    a->used = (uint64_t)n;
    a->fence = 0;
    uint32_t *b_hdr = (uint32_t *)((uint8_t *)b.contents + ent_bytes);
    uint32_t *b_tail = b_hdr + DMSH_GMEM_HDR_WORDS;
    nvn_gmem_fill(&plan, rng, nr, g_gmem_zero_buf.gpuAddress,
                  b.gpuAddress + (uint64_t)plan.l2_word_off * sizeof(uint32_t),
                  radix_word_off, b_hdr, b_tail);
    if (rad && rad_bytes) memcpy(b_tail + plan.total_words, rad, rad_bytes);
    free(rad);
    if (over) RED_ONCE(140, "raw global memory: %d more memory pools than the %d entries of the pool table; addresses in them are not reached", over, DMSH_GMEM_MAP_ENTRIES - 1);
    if (commit_res) res_commit();
    if (g_gmem_cur) {
        g_gmem_cur->fence = defer_fence_now();
        [g_gmem_pool addObject:g_gmem_cur];
        atomic_fetch_add_explicit(&g_gmem_pool_bytes, g_gmem_cur->len, memory_order_relaxed);
    }
    g_gmem_cur = a; g_gmem_buf = b; g_gmem_gen = gen; g_gmem_n = n;
    { static int said; if (!said++) MLOG("raw global memory: pool table of %d ranges (%zu KB unified L1/L2%s, pool generation %llu), rebuilt whenever a pool comes or goes", n - 1, tail_bytes >> 10, rad_bytes ? " + wide-VA radix fallback" : "", (unsigned long long)gen); }
    return b;
}
// Argument encoding reuses the current table when one exists; gmem_slot_note records the slot (and write log) and gmem_commit_patch rebuilds once at cb_seal before commit.
static id<MTLBuffer> gmem_map(void) { return gmem_map_ex(1); }
static id<MTLBuffer> gmem_map_for_encode(void) { return g_gmem_buf ? g_gmem_buf : gmem_map_ex(1); }
static uint64_t gmem_map_gpu(void) { return gmem_map_ex(1).gpuAddress; }
// A raw pointer read from a fixed storage-buffer word can reach a pool whose address no NVN getter handed out. Discover it before the draw, including when its argument block is
// reused; gmem_commit_patch then gives every block the complete table. Record the logical pool/run, not each interior pointer or the Metal buffer's page-rounded padding.
// The CPU sees only pointer values available now (or a complete queued inline update). GPU-generated values still rely on the table; this does not fix task/mesh ordering hangs.
static void gmem_discover(NvShader *sh, int stage) {
    // Fast per-pool-gen cache of already-discovered [lo, hi) ranges so hot draws do not re-lock g_mu 3 times per gptr site.
    static struct { uintptr_t lo, hi; } known[32];
    static int nknown; static uint64_t known_gen; static unsigned known_next;
    uint64_t pgen = atomic_load_explicit(&g_pool_gen, memory_order_relaxed);
    if (known_gen != pgen) { nknown = 0; known_gen = pgen; }
    if (!sh->rf.gptr) return;
    g_gptr_bindings++;
    for (int q = 0; q < sh->rf.ngptr; q++) {
        const p_bind_buf *u = &S.ssbo[stage][sh->rf.gptr[q].reg]; uint64_t off = sh->rf.gptr[q].off, ptr = 0;
        if (!u->addr || (u->size && (off > u->size || u->size - off < 8))) continue;
        uint64_t at = u->addr + off;
        if (at < u->addr || at > UINT64_MAX - 8) continue;
        int kind;
        if (!pend_read(at, 8, &ptr, &kind)) {
            // A declared size does not prove the source is mapped: sparse holes read zero on the GPU and may be PROT_NONE on the CPU.
            if (!nvn_host_readable(at, 8) || !mtl_addr_known(at, 8)) continue;
            memcpy(&ptr, (const void *)(uintptr_t)at, 8);
        }
        g_gptr_reads++;
        if (!ptr) continue;
        int hit = 0;
        for (int k = 0; k < nknown; k++) if (ptr >= known[k].lo && ptr < known[k].hi) { hit = 1; break; }
        if (hit) continue;
        uintptr_t lo = 0, hi = 0;
        os_unfair_lock_lock(&g_mu);
        int b = big_of(ptr), p = b < 0 ? pool_held_base(ptr, 1) : -1;
        if (b >= 0) { lo = g_big[b].lo; hi = g_big[b].hi; }
        else if (p >= 0) { lo = g_pools[p].lo; hi = g_pools[p].hi; }
        int fresh = hi > lo && !addr_meets(lo, hi);
        os_unfair_lock_unlock(&g_mu);
        if (fresh) { g_gptr_added++; g_gptr_bytes += hi - lo; }
        if (hi > lo) {
            mtl_vtouch_add((const void *)lo, hi - lo);
            mtl_pool_addressed((const void *)lo, hi - lo);
            uint64_t cur_gen = atomic_load_explicit(&g_pool_gen, memory_order_relaxed);
            if (cur_gen != known_gen) { nknown = 0; known_gen = cur_gen; }
            int idx = nknown < 32 ? nknown++ : (int)(known_next++ & 31u);
            known[idx].lo = lo; known[idx].hi = hi;
        }
    }
}
// An argument block holds the pool table that was current when it was encoded. A pool made after that, later in the submission or on another thread while it is encoded, is not in it, and a raw
// read of that pool gets 0: the failure that hung agl's task shaders (docs/reference/shaders.md, More memory pools than the raw pool table had entries). The GPU has not read the blocks of the
// command buffer yet, so at each commit, whole, segment or before a count wait (mdi_wait), their table words are pointed at a table of the pools as they are then (as #1407 does). A new table is built when the pools changed,
// not refilled in place, as earlier segments may be reading the old one. A block's write log is a bitmap of the entries of the table the shader searches: its word follows its table, and the log is
// read against that table (NvGmlLog), else a bit of the newer table would be decoded against the older one. Counted in the memory report: the words, those that held an older table than the
// current one, and those that held the current one behind the pools
@interface NvGmlLog : NSObject { @public id<MTLBuffer> b, map; int predicted; } @end   // a log and the table its bits index, as gml_read reads them: gmem_commit_patch may change the table before the GPU starts
@implementation NvGmlLog @end
static __unsafe_unretained NvGmlLog *g_gml_last;   // gml_take's: the submission's commit blocks hold it until it completes
typedef struct { uint64_t *w; void *log; } gmem_slot;   // a block's table word, and the NvGmlLog of its write log (NULL: the shader has none)
static gmem_slot *g_gmem_slots; static int g_gmem_nslots, g_gmem_cslots; static uint64_t g_gmem_words, g_gmem_older, g_gmem_behind;
static void gmem_slot_note(uint64_t *w, void *log) {
    if (g_gmem_nslots == g_gmem_cslots) { g_gmem_cslots = g_gmem_cslots ? 2 * g_gmem_cslots : 256; g_gmem_slots = realloc_or_die(g_gmem_slots, (size_t)g_gmem_cslots * sizeof *g_gmem_slots, "the raw pool table's word list"); }
    g_gmem_slots[g_gmem_nslots++] = (gmem_slot){w, log};
}
void mtl_gmem_words(uint64_t *words, uint64_t *older, uint64_t *behind) { *words = g_gmem_words; *older = g_gmem_older; *behind = g_gmem_behind; }
static void gmem_commit_patch(void) {
    int n = g_gmem_nslots; g_gmem_nslots = 0; if (!n || !g_gmem_buf) return;
    uint64_t was = g_gmem_buf.gpuAddress; int lag = atomic_load(&g_pool_gen) != g_gmem_gen;
    id<MTLBuffer> map = gmem_map_ex(0); uint64_t cur = map.gpuAddress;
    g_gmem_words += (uint64_t)n;
    for (int i = 0; i < n; i++) { const gmem_slot *k = &g_gmem_slots[i]; if (*k->w == cur) continue;
        if (*k->w != was) g_gmem_older++; else if (lag) g_gmem_behind++;
        *k->w = cur;
        if (k->log) ((__bridge NvGmlLog *)k->log)->map = map; }
}
// Where those stores land is known only once the GPU has run them, while the host's uniform shadows and its CPU reads of guest memory must not miss a GPU write (sbw / gw). Counted as a
// write anywhere, they refused every shadow of the submission and of the next ones: Donkey Kong Bananza's tunnel ran at 70 ms a frame, 4,533 passes a frame ended to land deferred updates.
// So each store also sets the bit of its pool table entry in a write log (DMSH_KIND_GMEM_LOG, a bitmap), each draw or dispatch with such stores gets its own log from a small pool, and the
// host learns the pools from it: until the learned set has stayed the same over GML_STABLE logs in a row, the stores count as a write anywhere; then as writes over the learned pools. A log
// read on completion that shows an entry in no learned pool adds that pool (before the set has settled, it starts the count again); if that submission had used the prediction, the shadows
// that relied on it are checked against the pool it missed (g_gsr): [RED] only when one lies in it. The missed pools are old ones the stores reach for the first time as the level streams in,
// not new ones (Donkey Kong Bananza: added 3.5-294 s before; no shadow covered a missed page in 7 misses when the log held pages). Pools, not pages: the game allocates new records as the
// level streams in, in the same pools (learned page by page, Donkey Kong Bananza's tunnel still met a new page 213 logs in), and a shader that writes a whole frame ran out of slots in a set
// of pages (Ocarina of Time's movie compute)
// GML_STABLE: 2 logs. While the set is learned every geometry draw after the stores waits for the GPU (geo_cpu_hazard): 8 logs gave Donkey Kong Bananza 9 frames of 300-540 ms
// when gameplay began. A pool found later is checked against the shadows that relied on it (g_gsr)
enum { GML_WORDS = DMSH_GMEM_MAP_ENTRIES / 32, GML_BYTES = GML_WORDS * 4, GML_MAX = 4096, GML_STABLE = 2, GML_ARM_IDLE = 256 };
static pthread_mutex_t g_gml_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_gml_lo[GML_MAX], g_gml_hi[GML_MAX], g_gml_last_sub[GML_MAX]; static int g_gml_n, g_gml_stable, g_gml_over;   // sorted disjoint learned ranges + last write sub; over: the set filled: a write anywhere from then on
static uint64_t g_gml_gen = 1;
static uint64_t g_gml_logs, g_gml_miss;
static NSMutableArray<id<MTLBuffer>> *g_gml_free;
// Replay-thread snapshot and per-submission dedup state for gml_take (reset in gml_sub_reset / pend_reset).
static uint64_t g_gml_snap_lo[GML_MAX], g_gml_snap_hi[GML_MAX]; static uint8_t g_gml_snap_hot[GML_MAX];
static int g_gml_snap_n, g_gml_snap_raw_n; static uint64_t g_gml_snap_sub, g_gml_snap_gen, g_gml_snap_key;
static uint64_t g_gml_sbw_pgen, g_gml_sbw_key;
static uint64_t g_gml_arm_sub, g_gml_arm_key, g_gml_arm_shgen; static int g_gml_arm_hit;
static uint64_t g_gml_rc_sub, g_gml_rc_key, g_gml_rc_cgen;
static uint64_t g_gml_drw_sub, g_gml_drw_dgen, g_gml_drw_key;
static void gml_sub_reset(void) { g_gml_snap_sub = 0; g_gml_sbw_pgen = 0; g_gml_arm_sub = 0; g_gml_rc_sub = 0; g_gml_drw_sub = 0; }
// Insert [lo, hi) into sorted disjoint g_gml_lo/hi, coalescing adjacent/overlapping intervals. Caller holds g_gml_mu.
// Returns 1 if newly added/extended, 0 if already contained, -1 if GML_MAX overflowed.
static int gml_insert_locked(uint64_t lo, uint64_t hi, uint64_t cur_sub) {
    int a = 0, b = g_gml_n;
    while (a < b) { int m = (a + b) / 2; if (g_gml_hi[m] < lo) a = m + 1; else b = m; }
    if (a < g_gml_n && g_gml_lo[a] <= lo && hi <= g_gml_hi[a]) {
        int was_cold = g_gml_last_sub[a] && cur_sub >= g_gml_last_sub[a] && cur_sub - g_gml_last_sub[a] >= GML_ARM_IDLE;
        g_gml_last_sub[a] = cur_sub;
        if (was_cold) g_gml_gen++;
        return 0;
    }
    int end = a;
    while (end < g_gml_n && g_gml_lo[end] <= hi) end++;
    if (a == end) {
        if (g_gml_n == GML_MAX) { g_gml_over = 1; g_gml_gen++; return -1; }
        if (a < g_gml_n) {
            memmove(g_gml_lo + a + 1, g_gml_lo + a, (size_t)(g_gml_n - a) * sizeof *g_gml_lo);
            memmove(g_gml_hi + a + 1, g_gml_hi + a, (size_t)(g_gml_n - a) * sizeof *g_gml_hi);
            memmove(g_gml_last_sub + a + 1, g_gml_last_sub + a, (size_t)(g_gml_n - a) * sizeof *g_gml_last_sub);
        }
        g_gml_lo[a] = lo; g_gml_hi[a] = hi; g_gml_last_sub[a] = cur_sub;
        g_gml_n++;
    } else {
        uint64_t nlo = MIN(lo, g_gml_lo[a]), nhi = MAX(hi, g_gml_hi[end - 1]);
        g_gml_lo[a] = nlo; g_gml_hi[a] = nhi; g_gml_last_sub[a] = cur_sub;
        int drop = end - a - 1;
        if (drop > 0) {
            if (end < g_gml_n) {
                memmove(g_gml_lo + a + 1, g_gml_lo + end, (size_t)(g_gml_n - end) * sizeof *g_gml_lo);
                memmove(g_gml_hi + a + 1, g_gml_hi + end, (size_t)(g_gml_n - end) * sizeof *g_gml_hi);
                memmove(g_gml_last_sub + a + 1, g_gml_last_sub + end, (size_t)(g_gml_n - end) * sizeof *g_gml_last_sub);
            }
            g_gml_n -= drop;
        }
    }
    g_gml_gen++;
    return 1;
}
static void gml_snap_normalize(uint64_t *los, uint64_t *his, uint8_t *hot, int *pn) {
    int n = *pn;
    if (n <= 1) return;
    int ok = 1;
    for (int i = 1; i < n; i++) if (los[i] <= his[i - 1]) { ok = 0; break; }
    if (ok) return;
    for (int i = 1; i < n; i++) {
        uint64_t lo = los[i], hi = his[i]; uint8_t h = hot[i]; int j = i;
        while (j > 0 && los[j - 1] > lo) { los[j] = los[j - 1]; his[j] = his[j - 1]; hot[j] = hot[j - 1]; j--; }
        los[j] = lo; his[j] = hi; hot[j] = h;
    }
    int w = 0;
    for (int i = 0; i < n; i++) {
        if (his[i] <= los[i]) continue;
        if (w && los[i] <= his[w - 1]) {
            if (his[i] > his[w - 1]) his[w - 1] = his[i];
            hot[w - 1] |= hot[i];
        } else {
            los[w] = los[i]; his[w] = his[i]; hot[w] = hot[i]; w++;
        }
    }
    *pn = w;
}
static void gml_read(id<MTLBuffer> b, id<MTLBuffer> map, int predicted, uint64_t fence, NSMutableData *writes) {   // map: the table the shader used, whose entries the bits name
    const uint32_t *w = (const uint32_t *)b.contents; const uint8_t *t = (const uint8_t *)map.contents;
    int added = 0, shadowed = 0; double age_lo = 1e30, age_hi = -1;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    uint64_t cur_sub = atomic_load_explicit(&g_sub_serial_pub, memory_order_relaxed);
    int nr = 0, unchecked = 0; static uint64_t rlo[GSR_N], rhi[GSR_N];   // the shadows that relied on this submission's writes, under g_gml_mu
    addr_range touch[64]; int ntouch = 0;
    pthread_mutex_lock(&g_gml_mu);
    if (predicted) { pthread_mutex_lock(&g_gsr_mu);
        uint64_t n = g_gsr_n, first = n > GSR_N ? n - GSR_N : 0;
        if (first && g_gsr[first % GSR_N].fence >= fence) unchecked = 1;   // the ring no longer holds all of them
        for (uint64_t i = first; i < n; i++) if (g_gsr[i % GSR_N].fence >= fence) { rlo[nr] = g_gsr[i % GSR_N].lo; rhi[nr++] = g_gsr[i % GSR_N].hi; }
        pthread_mutex_unlock(&g_gsr_mu); }
    g_gml_logs++;
    for (int i = 0; i < GML_WORDS && (writes || !g_gml_over); i++) for (uint32_t bits = w[i]; bits && (writes || !g_gml_over); bits &= bits - 1) {
        uint64_t e[2]; memcpy(e, t + (size_t)(i * 32 + __builtin_ctz(bits)) * DMSH_GMEM_MAP_ENTRY, sizeof e);
        if (e[1] <= e[0]) continue;
        if (writes) {
            post_op range = {.addr = e[0], .copy_end = e[1]};
            [writes appendBytes:&range length:sizeof range];
        }
        if (g_gml_over) continue;
        int ins = gml_insert_locked(e[0], e[1], cur_sub);
        if (ins <= 0) continue;
        if (predicted) for (int j = 0; j < nr; j++) if (e[0] < rhi[j] && rlo[j] < e[1]) { shadowed++; break; }   // under a shadow? The whole pool counts: the log does not say where in it
        os_unfair_lock_lock(&g_mu);
        int p = pool_peek(e[0]);
        double age = p >= 0 ? (double)(now - g_pools[p].born) / 1e6 : -1;
        // Mark single-pool/segment raw-store targets in g_vtouch so subsequent texture init cannot carve or skip them,
        // without poisoning multi-segment REACH_SPANs.
        if (p >= 0 && g_pools[p].reach != REACH_SPAN && (uint64_t)g_pools[p].lo <= e[0] && (uint64_t)g_pools[p].hi >= e[1] && ntouch < 64)
            touch[ntouch++] = (addr_range){(uintptr_t)e[0], (uintptr_t)e[1]};
        os_unfair_lock_unlock(&g_mu);
        if (age >= 0) { if (age < age_lo) age_lo = age; if (age > age_hi) age_hi = age; }
        added++;
        if (g_gml_n <= 64) MLOG("raw global memory: stores reach %#llx..%#llx (pool table entry %d)", (unsigned long long)e[0], (unsigned long long)e[1], i * 32 + __builtin_ctz(bits));   // which pools a store went to: a game's CPU data in one (PRAGMATA's draw items) means a misplaced store
    }
    // Once the prediction has begun, a pool found late is added and the prediction goes on: going back to a write anywhere until more logs agreed (8 then) made every geometry draw
    // after the stores wait for the GPU (geo_cpu_hazard), 400-2,000 ms frames for a second or more after each miss in Donkey Kong Bananza, and bought nothing, as the next late
    // pool is missed the same way and every miss is checked (g_gsr)
    if (added && g_gml_stable < GML_STABLE) g_gml_stable = 0; else if (g_gml_stable < INT_MAX) g_gml_stable++;
    if (predicted && added) g_gml_miss += added;
    uint64_t logs = g_gml_logs, miss = g_gml_miss; int learned = g_gml_n, over = g_gml_over;
    [g_gml_free addObject:b];
    pthread_mutex_unlock(&g_gml_mu);
    for (int i = 0; i < ntouch; i++) mtl_vtouch_add((const void *)touch[i].lo, touch[i].hi - touch[i].lo);
    if (over) RED_ONCE(141, "raw global memory: the stores wrote in more than %d pools: they count as a write anywhere from now on", GML_MAX);
    if (predicted && added) {   // learned after the fact: harmful only if a shadow that relied on this submission's writes lies in a pool they missed
        static int lines; int bad = shadowed || unchecked;
        if (bad || lines++ < 8) MLOG("%sraw global memory: the stores wrote in %d pool(s) the host had not learned (log %llu, %llu such pools so far, %d learned; the pools were added %.0f-%.0f ms before): "
            "%d of them hold one of the %d uniform shadows taken from that submission on%s", bad ? "[RED] " : "", added, (unsigned long long)logs,
            (unsigned long long)miss, learned, age_lo < 1e30 ? age_lo : -1.0, age_hi, shadowed, nr,
            shadowed ? ": those shadows may have missed the write" : unchecked ? "; the shadow record had already wrapped, so not all could be checked" : ""); }
}
static void gml_writeback(NSArray<NvGmlLog *> *logs, uint64_t fence) {
    NSMutableData *writes = [NSMutableData data];
    for (NvGmlLog *log in logs) gml_read(log->b, log->map, log->predicted, fence, writes);
    size_t count = writes.length / sizeof(post_op);
    if (!count) return;
    post_op *ranges = writes.mutableBytes;
    qsort(ranges, count, sizeof *ranges, post_shadow_order);
    uint64_t lo = ranges[0].addr, hi = ranges[0].copy_end;
    for (size_t i = 1; i < count; i++) {
        if (ranges[i].addr > hi) {
            nvn_shadow_writeback(lo, hi - lo);
            lo = ranges[i].addr;
        }
        hi = MAX(hi, ranges[i].copy_end);
    }
    nvn_shadow_writeback(lo, hi - lo);
}
static uint64_t gml_take(id<MTLBuffer> map) {
    uint64_t nvn_shadow_gen(void); int nvn_shadow_active(void); int nvn_shadow_arm_gml(const uint64_t *, const uint64_t *, const uint8_t *, int);
    pthread_mutex_lock(&g_gml_mu);
    if (!g_gml_free) g_gml_free = [NSMutableArray array];
    id<MTLBuffer> b = g_gml_free.lastObject; if (b) [g_gml_free removeLastObject];
    int predict = !g_gml_over && g_gml_stable >= GML_STABLE;
    { static int said; if (predict && !said++) MLOG("raw global memory: the stores' writes are predicted from now on: %d pool(s) learned over %llu logs", g_gml_n, (unsigned long long)g_gml_logs); }
    int n = 0;
    if (predict) {
        if (g_gml_snap_sub != g_sub_serial || g_gml_snap_gen != g_gml_gen || g_gml_snap_raw_n != g_gml_n) {
            int raw_n = g_gml_n;
            n = raw_n;
            if (n > 0) {
                memcpy(g_gml_snap_lo, g_gml_lo, (size_t)n * sizeof *g_gml_lo);
                memcpy(g_gml_snap_hi, g_gml_hi, (size_t)n * sizeof *g_gml_hi);
                for (int i = 0; i < n; i++) {
                    uint64_t ls = g_gml_last_sub[i];
                    g_gml_snap_hot[i] = (!ls || g_sub_serial < ls || g_sub_serial - ls < GML_ARM_IDLE) ? 1 : 0;
                }
                gml_snap_normalize(g_gml_snap_lo, g_gml_snap_hi, g_gml_snap_hot, &n);
            }
            g_gml_snap_n = n; g_gml_snap_raw_n = raw_n; g_gml_snap_sub = g_sub_serial; g_gml_snap_gen = g_gml_gen; g_gml_snap_key++;
        } else {
            n = g_gml_snap_n;
        }
    }
    pthread_mutex_unlock(&g_gml_mu);
    int shadow = 0;
    if (predict && n > 0) {
        uint64_t key = g_gml_snap_key;
        g_sbw_gen++; g_ubo_rc_gen++; g_hu_gen++;
        if (g_rc_reports.n && (g_gml_rc_sub != g_sub_serial || g_gml_rc_key != key || g_gml_rc_cgen != g_rc_change_gen)) {
            rc_gpu_write_ranges(g_gml_snap_lo, g_gml_snap_hi, n);
            g_gml_rc_sub = g_sub_serial; g_gml_rc_key = key; g_gml_rc_cgen = g_rc_change_gen;
        }
        if (g_drain_sub == g_sub_serial && !g_drw_over && (g_gml_drw_sub != g_sub_serial || g_gml_drw_dgen != g_drain_gen || g_gml_drw_key != key)) {
            for (int i = 0; i < n && !g_drw_over; i++) drw_note(g_gml_snap_lo[i], g_gml_snap_hi[i] - g_gml_snap_lo[i]);
            g_gml_drw_sub = g_sub_serial; g_gml_drw_dgen = g_drain_gen; g_gml_drw_key = key;
        }
        if (g_vk_n) vk_gpu_write_ranges(g_gml_snap_lo, g_gml_snap_hi, n);
        if (mtl_ub_snap_mode()) ubd_dirty_ranges(g_gml_snap_lo, g_gml_snap_hi, n);
        if (!g_sbw_over && (g_gml_sbw_pgen != g_pend_gen || g_gml_sbw_key != key)) {
            if (!gwi_put(&g_sbw_w, g_gml_snap_lo, g_gml_snap_hi, 1, n, 1)) g_sbw_over = 1;   // whole, the small ones too: they come sorted, and by page a few thousand would take up to 64 entries each in every table
            g_gml_sbw_pgen = g_pend_gen; g_gml_sbw_key = key;
        }
        uint64_t shgen = nvn_shadow_gen();
        if (g_gml_arm_sub != g_sub_serial || g_gml_arm_key != key || g_gml_arm_shgen != shgen) {
            g_gml_arm_hit = nvn_shadow_arm_gml(g_gml_snap_lo, g_gml_snap_hi, g_gml_snap_hot, n);
            g_gml_arm_sub = g_sub_serial; g_gml_arm_key = key; g_gml_arm_shgen = nvn_shadow_gen();
        }
        shadow = g_gml_arm_hit;
    } else if (!predict) {
        sbw_note(0, 0, SBW_GPU);
        shadow = nvn_shadow_active();
    }
    if (!b) { b = [g_dev newBufferWithLength:GML_BYTES options:MTLResourceStorageModeShared]; res_add(b); res_commit(); }
    memset(b.contents, 0, GML_BYTES);
    g_gml_on = 1; uint64_t fence = g_fence + 1;   // this submission's fence (mtl_sub_commit)
    NvGmlLog *log = [NvGmlLog new]; log->b = b; log->map = map; log->predicted = predict; g_gml_last = log;
    if (shadow) {
        if (!g_gml_writebacks) g_gml_writebacks = [NSMutableArray array];
        [g_gml_writebacks addObject:log];
    } else [g_commit_blocks addObject:^{ gml_read(log->b, log->map, predict, fence, nil); }];
    return b.gpuAddress;
}
static id<MTLBuffer> zero_bank(void) { static __strong id<MTLBuffer> b; if (!b) { b = [g_dev newBufferWithLength:65536 options:MTLResourceStorageModeShared]; res_add(b); } return b; }
static uint64_t zero_bank_gpu(void) { static uint64_t gpu; if (!gpu) gpu = zero_bank().gpuAddress; return gpu; }
// A uniform slot that reads the zero bank is reported once per shader, stage, slot and reason (unbound / unmapped), not once a run: one counter for every case let the first hide the
// others, and which one came first changed with the scene (Ocarina of Time's foliage compute shader a039399e6336de1b printed cb3 in one scene and cb2 in another, and no other shader's
// slot could show after either). At most CB_MISS_MAX cases are listed, then one closing line; the lock covers argument blocks encoded on more than one thread
enum { CB_MISS_MAX = 64 };
static uint64_t g_cb_miss[CB_MISS_MAX], g_cb_miss_over; static int g_cb_miss_n;
static int cb_miss_first(const char *name, int stage, int reg, int unmapped) {
    static os_unfair_lock mu = OS_UNFAIR_LOCK_INIT;
    uint64_t h = 1469598103934665603ull; for (const char *c = name; *c; c++) h = (h ^ (uint8_t)*c) * 1099511628211ull;
    h = (h ^ ((uint64_t)(uint32_t)stage << 16 | (uint64_t)(uint32_t)reg << 1 | (unmapped != 0))) * 1099511628211ull;
    int first = 0, over = 0;
    os_unfair_lock_lock(&mu);
    int i = 0; while (i < g_cb_miss_n && g_cb_miss[i] != h) i++;
    if (i == g_cb_miss_n) { if (g_cb_miss_n < CB_MISS_MAX) { g_cb_miss[g_cb_miss_n++] = h; first = 1; } else over = !g_cb_miss_over++; }
    os_unfair_lock_unlock(&mu);
    if (over) MLOG("[RED] more than %d uniform slots have no buffer bound: the others are not listed", CB_MISS_MAX);
    return first;
}
static uint64_t g_ubs_made, g_ubs_bytes, g_ubs_reused, g_ubs_direct, g_ubs_sub, g_ubs_sub_gpu;
static inline ubq_slot *ubq_find_clean(uint64_t addr, uint64_t need_len) {
    mtl_ubq *t = g_ubq_cur_tab;
    if (!t || !t->n) return NULL;
    uint32_t mask = t->cap - 1;
    for (uint32_t h = ubq_hash(addr, mask); ; h = (h + 1) & mask) {
        ubq_slot *s = &t->slot[h];
        if (s->gen != t->gen) return NULL;
        if (s->addr == addr) {
            if (need_len > s->len) return NULL;
            if (s->state == 0) {
                if (ubwp_since(addr, addr + s->copy_len, t->done)) { s->state = 2; g_ubs_sub_gpu++; return NULL; }
                s->state = 1;
                if (g_gml_on) { pthread_mutex_lock(&g_gsr_mu); uint64_t i = g_gsr_n++ % GSR_N; g_gsr[i].fence = g_fence + 1; g_gsr[i].lo = addr; g_gsr[i].hi = addr + s->copy_len; pthread_mutex_unlock(&g_gsr_mu); }
            }
            return s->state == 1 ? s : NULL;
        }
    }
}
static sbq_slot *sbq_find(__unsafe_unretained NvShader *sh, uint64_t addr, uint64_t size) {
    mtl_sbq *t = g_sbq_cur_tab;
    if (!t || !t->n || !size || size > SBQ_MAX || addr > UINT64_MAX - size) return NULL;
    // Refuse if another writable binding of this dispatch can write into [addr, addr + size).
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *w = &sh->rf.b[i];
        if ((w->kind == NVN_RB_GMEM || w->kind == NVN_RB_SBUFU || w->kind == NVN_RB_SBUFQ) && w->rw) return NULL;
        if (w->kind != NVN_RB_SBUFP || !w->rw || w->reg >= 16 || (sh->sb_ro >> w->reg & 1)) continue;
        const p_bind_buf *wu = &S.ssbo[5][w->reg];
        if (!wu->addr) continue;
        uint64_t whi = 0;
        if (wu->size) {
            whi = wu->size > UINT64_MAX - wu->addr ? UINT64_MAX : wu->addr + wu->size;
        } else {
            uint64_t plo = 0, phi = 0;
            if (!mtl_pool_span(wu->addr, &plo, &phi) || phi <= wu->addr) return NULL;
            whi = phi;
        }
        if (wu->addr < addr + size && addr < whi) return NULL;
    }
    uint32_t mask = t->cap - 1;
    for (uint32_t h = ubq_hash(addr, mask); ; h = (h + 1) & mask) {
        sbq_slot *s = &t->slot[h];
        if (s->gen != t->gen) return NULL;
        if (s->addr != addr) continue;
        if (size > s->len || size > s->copy_len) return NULL;
        if (g_sbw_over || g_pend_over || pend_hits(addr, size) || sbw_hits_exact(addr, addr + size) || hw_sub_hits(addr, addr + size) || ubwp_since_exact(addr, addr + size, t->done)) {
            g_sbq_gpu++;
            return NULL;
        }
        if (g_gml_on) { pthread_mutex_lock(&g_gsr_mu); uint64_t i = g_gsr_n++ % GSR_N; g_gsr[i].fence = g_fence + 1; g_gsr[i].lo = addr; g_gsr[i].hi = addr + size; pthread_mutex_unlock(&g_gsr_mu); }
        g_sbq_used++;
        return s;
    }
}
// Bindless handle (TEXU / SAMPU): the 32-bit word at byte offset off of uniform slot reg = the low 32 bits of the NVN handle the game wrote there (low 20 bits texture ID, high 12 bits sampler ID).
// Read on the CPU side at replay time (the memory at the same moment a real GPU would read it at execution); slot unbound / out of range / unreadable = 0 (empty slot: dummy texture / dummy sampler).
// A location with a GPU-side write queued in this submit (pend_hits) is still read at its current value; the first case is reported red.
// The same read serves storage buffer addresses kept in uniform memory (SBUFU: 8 bytes)
typedef struct {
    uint64_t addr, size, dgen, pgen, sgen;
    int pend_n;
    uint8_t state;   // 0 = empty, 1 = clean whole-buffer (base != NULL), 2 = whole-buffer ineligible in this epoch
    const uint8_t *base;
} ubo_rc_ent;
static ubo_rc_ent g_ubo_rc[NVN_RESOURCE_STAGES][16];
static __attribute__((noinline)) int ubo_read_slow(int stage, int reg, int off, size_t n, void *out) {
    const p_bind_buf *u = &S.ubo[stage][reg];
    if (__builtin_expect(pc_tp() == g_pc_rep_tp && !g_sbw_over && u->size <= UINT64_MAX - u->addr, 1)) {
        ubo_rc_ent *c = &g_ubo_rc[stage][reg];
        if (__builtin_expect(g_pend_over, 0)) {
            c->base = NULL; c->state = 0;
        } else {
            uint64_t dgen = g_ubo_rc_gen, pgen = pool_gen_cur(), sgen = nvn_sparse_gen_fast();
            if (__builtin_expect(c->state && c->addr == u->addr && c->size == u->size && c->dgen == dgen && c->pgen == pgen && c->sgen == sgen, 1)) {
                if (__builtin_expect(c->state == 1, 1)) {
                    if (__builtin_expect(c->pend_n == g_npend, 1)) {
                        memcpy(out, c->base + off, n);
                        return 1;
                    }
                    if (pend_last(u->addr, u->size) == -1) {
                        c->pend_n = g_npend;
                        memcpy(out, c->base + off, n);
                        return 1;
                    }
                    c->base = NULL; c->state = 2; c->pend_n = g_npend;
                    goto slow;
                }
                if (g_npend >= c->pend_n) goto slow;
            }
            const uint8_t *base = NULL;
            if ((!g_nubd || !ubd_hits(u->addr, u->addr + u->size)) && pend_last(u->addr, u->size) == -1) {
                if (g_ubq_cur_tab && mtl_ub_snap_mode() >= 2 && u->size <= UBQ_MAX) {
                    if (!sbw_hits(u->addr, u->addr + u->size)) {
                        ubq_slot *qs = ubq_find_clean(u->addr, u->size);
                        if (qs) base = qs->cpu;
                        else if (!ubq_find_clean(u->addr, 1)) {
                            void *mb; uint64_t mo;
                            if (mtl_addr(u->addr, u->size, &mb, &mo)) base = (const uint8_t *)(uintptr_t)u->addr;
                        }
                    }
                } else {
                    void *mb; uint64_t mo;
                    if (mtl_addr(u->addr, u->size, &mb, &mo)) base = (const uint8_t *)(uintptr_t)u->addr;
                }
            }
            *c = (ubo_rc_ent){u->addr, u->size, dgen, pgen, sgen, g_npend, base ? 1 : 2, base};
            if (base) {
                memcpy(out, base + off, n);
                return 1;
            }
        }
    }
slow:;
    uint64_t a = u->addr + (uint64_t)off;
    if (g_nubd && ubd_hits(a, a + n) && ubd_covers(a, a + n)) { ubd_read(a, n, out); return 1; }   // written by an inline update deferred in this pass
    int pe = pend_last(a, n);
    if (pe != -1) {
        uint64_t g; const uint8_t *p;
        if (ubp_shadow(a, a + n, &g, &p)) { ubc_wait(g_ubp_ready); memcpy(out, p, n); return 1; }   // memory and the inline updates queued over it
        int kind;
        if (pend_read_at(pe, a, n, out, &kind)) return 1;   // written by an inline update queued in this submission: its data
        RED_ONCE(47, "the uniform buffer holding bindless handles (stage %d slot %d +%#x) has GPU-side writes in this submission (%s): the current value is read", stage, reg, off,
                 kind == 2 ? "a buffer copy" : kind == 3 ? "a fill" : kind == 1 ? "an inline update covering part of it" : "more writes than the host tracks");
    } else if (g_ubq_cur_tab && mtl_ub_snap_mode() >= 2 && u->size <= UBQ_MAX && !g_sbw_over && !sbw_hits(a, a + n)) {
        ubq_slot *qs = ubq_find_clean(u->addr, (uint64_t)off + n);
        if (qs) { memcpy(out, qs->cpu + off, n); return 1; }
    }
    // A pool's buffer wraps guest memory without a copy (mtl_pool_add), so its contents at mo are the guest bytes at the address itself: read there, once a pool is found to hold
    // them. Asking the buffer for its contents cost a message, and, contents being an inner pointer, a retain and autorelease of the buffer at every handle read (Fire Emblem:
    // Fortune's Weave: about 4% of the submit thread's samples, and as much again draining the autorelease pool at commit)
    void *mb; uint64_t mo;
    if (!mtl_addr(a, n, &mb, &mo)) { memset(out, 0, n); return 0; }
    memcpy(out, (const void *)(uintptr_t)a, n);
    return 1;
}
static inline __attribute__((always_inline)) int ubo_read(int stage, int reg, int off, size_t n, void *out) {
    if (__builtin_expect((unsigned)stage >= NVN_RESOURCE_STAGES || (unsigned)reg >= 16, 0)) { memset(out, 0, n); return 0; }
    const p_bind_buf *u = &S.ubo[stage][reg];
    if (__builtin_expect(!u->addr || off < 0 || (uint64_t)off > u->size || n > u->size - (uint64_t)off, 0)) { memset(out, 0, n); return 0; }
    if (__builtin_expect(pc_tp() == g_pc_rep_tp && !g_sbw_over && !g_pend_over, 1)) {
        const ubo_rc_ent *c = &g_ubo_rc[stage][reg];
        if (__builtin_expect(c->state == 1 && c->addr == u->addr && c->size == u->size && c->pend_n == g_npend &&
                             c->dgen == g_ubo_rc_gen && c->pgen == pool_gen_cur() && c->sgen == nvn_sparse_gen_fast(), 1)) {
            memcpy(out, c->base + off, n);
            return 1;
        }
    }
    return ubo_read_slow(stage, reg, off, n, out);
}
// Hoist clean-UBO base resolution outside per-element array loops (SAMPU / TEXU / draw_samples_rt).
static inline const uint8_t *ubo_rc_base(int stage, int reg, uint64_t *sz_out) {
    if (__builtin_expect((unsigned)stage >= NVN_RESOURCE_STAGES || (unsigned)reg >= 16, 0)) return NULL;
    const p_bind_buf *u = &S.ubo[stage][reg];
    if (__builtin_expect(!u->addr || !u->size || pc_tp() != g_pc_rep_tp || g_sbw_over || g_pend_over, 0)) return NULL;
    const ubo_rc_ent *c = &g_ubo_rc[stage][reg];
    uint64_t dgen = g_ubo_rc_gen, pgen = pool_gen_cur(), sgen = nvn_sparse_gen_fast();
    if (__builtin_expect(c->state == 1 && c->addr == u->addr && c->size == u->size && c->pend_n == g_npend &&
                         c->dgen == dgen && c->pgen == pgen && c->sgen == sgen, 1)) {
        *sz_out = c->size; return c->base;
    }
    uint32_t tmp;
    if (u->size >= 4 && ubo_read_slow(stage, reg, 0, 4, &tmp) && c->state == 1 && c->addr == u->addr && c->size == u->size &&
        c->pend_n == g_npend && c->dgen == dgen && c->pgen == pgen && c->sgen == sgen) {
        *sz_out = c->size; return c->base;
    }
    return NULL;
}
typedef struct { const uint8_t *base[16]; uint64_t sz[16]; uint16_t probed; } ubo_local_rc;
static inline __attribute__((always_inline)) int ubo_local_read(ubo_local_rc *rc, int stage, int reg, int off, size_t n, void *out) {
    if (__builtin_expect((unsigned)reg < 16, 1)) {
        if (__builtin_expect(!(rc->probed & (1u << reg)), 0)) {
            rc->probed |= (uint16_t)(1u << reg);
            rc->base[reg] = ubo_rc_base(stage, reg, &rc->sz[reg]);
        }
        const uint8_t *b = rc->base[reg];
        if (__builtin_expect(b != NULL, 1)) {
            if (__builtin_expect(off >= 0 && (uint64_t)off <= rc->sz[reg] && n <= rc->sz[reg] - (uint64_t)off, 1)) {
                memcpy(out, b + off, n);
                return 1;
            }
            memset(out, 0, n); return 0;
        }
    }
    return ubo_read(stage, reg, off, n, out);
}
static inline __attribute__((always_inline)) uint32_t ubo_local_handle(ubo_local_rc *rc, int stage, int reg, int off) { uint32_t h = 0; ubo_local_read(rc, stage, reg, off, 4, &h); return h; }
static inline __attribute__((always_inline)) uint32_t ubo_local_bind_handle(ubo_local_rc *rc, int stage, const nvn_rbind *b) {
    uint32_t h = ubo_local_handle(rc, stage, b->reg, b->off);
    if (b->soff) {
        uint32_t other = ubo_local_handle(rc, stage, b->sreg, b->soff - 1);
        h |= b->raw_id ? other << 20 : other;
    }
    return h;
}
static inline __attribute__((always_inline)) uint32_t ubo_handle(int stage, int reg, int off) { uint32_t h = 0; ubo_read(stage, reg, off, 4, &h); return h; }
static uint32_t push_handle(int stage, int off) { uint32_t h = 0; const uint8_t *pb = S.push[stage == 5 ? 1 : 0]; if ((unsigned)off + 4u <= sizeof S.push[0]) memcpy(&h, pb + off, 4); return h; }
// The handle a TEXU / SAMPU binding reads: a word, or two the shader ORs (handle type 1), which hold the texture and the sampler in either order. Unreal Engine 5.4's lighting shaders on the Switch 2 put the
// shared sampler's word first, so its G-buffer textures read as ID 0 from the first word alone: the dummy, and a black scene
// Handle type 2 shifts the raw sampler ID into the high bits before the OR.
static inline __attribute__((always_inline)) uint32_t ubo_bind_handle(int stage, const nvn_rbind *b) {
    uint32_t h = ubo_handle(stage, b->reg, b->off);
    if (b->soff) {
        uint32_t other = ubo_handle(stage, b->sreg, b->soff - 1);
        h |= b->raw_id ? other << 20 : other;
    }
    return h;
}
// A handle in uniform memory is relative to the pools active when the draw runs, just like an explicitly bound handle.
static int ubo_tex_id(uint32_t h) { if (!h) return -1; int t = (int)(h & 0xfffff); return t ? t + S.tex_base : tex_slot0_id(); }
static int ubo_samp_id(uint32_t h) { int s = (int)(h >> 20); return s ? s + S.samp_base : h ? SAMP_POOL_ZERO : 0; }
// A SAMPU binding's sampler ID: from its handle, or the separate sampler word of the driver table (sreg DMSH_SREG_C2, whose IDs are moved already, as the words TEXA / SAMPA read)
static inline __attribute__((always_inline)) int sampu_id_rc(ubo_local_rc *rc, int stage, const nvn_rbind *b, int k) {
    if (b->soff && b->sreg == DMSH_SREG_C2) return bound_samp_id(c2_handle(stage, b->soff - 1u));
    int off = b->off + (k < 0 ? 0 : 8 * k);
    if (b->raw_id) {   // SeparateSamplerId: an ID of 0 in a readable uniform word selects the reserved sampler
        uint32_t sid;
        if (!ubo_local_read(rc, stage, b->reg, off, sizeof sid, &sid)) return 0;
        if (b->soff) sid |= ubo_local_handle(rc, stage, b->sreg, b->soff - 1) >> 20;
        return sid ? ubo_samp_id(sid << 20) : SAMP_POOL_ZERO;
    }
    return ubo_samp_id(k < 0 ? ubo_local_bind_handle(rc, stage, b) : ubo_local_handle(rc, stage, b->reg, off));
}
static inline int sampu_id(int stage, const nvn_rbind *b, int k) {
    if (b->soff && b->sreg == DMSH_SREG_C2) return bound_samp_id(c2_handle(stage, b->soff - 1u));
    int off = b->off + (k < 0 ? 0 : 8 * k);
    if (b->raw_id) {   // SeparateSamplerId: an ID of 0 in a readable uniform word selects the reserved sampler
        uint32_t sid;
        if (!ubo_read(stage, b->reg, off, sizeof sid, &sid)) return 0;
        if (b->soff) sid |= ubo_handle(stage, b->sreg, b->soff - 1) >> 20;
        return sid ? ubo_samp_id(sid << 20) : SAMP_POOL_ZERO;
    }
    return ubo_samp_id(k < 0 ? ubo_bind_handle(stage, b) : ubo_handle(stage, b->reg, off));
}
// The sampler ID a sampler binding reads in the current state: SAMPT the sampler part of a combined handle (texture ID | sampler ID << 20), SAMPU the same with the handle in a uniform buffer,
// SAMPI a sampler ID the shader names as a constant
// Mip level count of a registered texture view without triggering lazy texture creation or Obj-C messages (0 = unknown / unregistered / gone). Caller holds g_rmu.
static inline unsigned treg_levels(int tid) {
    if (tid < 0 || tid >= g_ntreg) return 0;
    const treg_t *r = &g_treg[tid];
    if (!r->ok || r->gone) return 0;
    if (r->view && r->view_nl && (!r->sp || r->view_ser == treg_ep())) return r->view_nl;
    unsigned n = r->t.d.levels ? r->t.d.levels : 1;
    if (r->t.d.target == 5 || r->t.d.target == 6) n = 1;
    if (r->has_v && r->v.set_levels) {
        unsigned l0 = r->v.base_level;
        if (l0 >= n) return 0;
        unsigned nl = r->v.nlevels ? r->v.nlevels : n - l0;
        n = nl < n - l0 ? nl : n - l0;
    }
    return n;
}
// Texture ID paired with a single-sampler binding (SAMPT, SAMP, single SAMPU, SAMPI, and their border twins), or -1 if unknown.
static int samp_tex_id(__unsafe_unretained NvShader *sh, int nvn_stage, const nvn_rbind *b) {
    if (b->kind == NVN_RB_SAMPT) return b->reg < NTEX ? bound_tex_id(bound_tex(nvn_stage, b->reg)) : -1;
    if (b->ptex && b->ptex <= sh->rf.nb) {
        const nvn_rbind *t = &sh->rf.b[b->ptex - 1];
        if (t->kind == NVN_RB_TEX) return bound_tex_id(bound_tex(nvn_stage, t->reg));
        if (t->kind == NVN_RB_TEXU && !t->n) return ubo_tex_id(ubo_bind_handle(nvn_stage, t));
        if (t->kind == NVN_RB_TEXA && t->n == 1) return bound_tex_id(c2_handle(nvn_stage, t->off));
    }
    if (b->kind == NVN_RB_SAMPU && !b->n && !b->raw_id)
        return ubo_tex_id(b->soff && b->sreg == DMSH_SREG_C2 ? ubo_handle(nvn_stage, b->reg, b->off) : ubo_bind_handle(nvn_stage, b));
    return -1;
}
static inline void aniso_lone_log(__unsafe_unretained NvShader *sh, int nvn_stage, int sid) {
    static int nlog;
    if (nlog < 8 && !(sh->logged & 64)) {
        sh->logged |= 64; nlog++;
        MLOG("DM_NVN_ANISO: shader %s (stage %d) reads a single-level texture through sampler %d: the game's anisotropy %g, not the raised one",
             sh->key, nvn_stage, sid, g_sreg[sid].aniso);
    }
}
static inline __attribute__((always_inline)) int bind_sid_rc(ubo_local_rc *rc, int nvn_stage, const nvn_rbind *b) {
    int reg = b->reg;
    if (b->kind == NVN_RB_SAMPU) return sampu_id_rc(rc, nvn_stage, b, -1);
    if (b->kind == NVN_RB_SAMPI) return reg ? reg + S.samp_base : SAMP_POOL_ZERO;
    if ((unsigned)nvn_stage >= NVN_RESOURCE_STAGES) return 0;
    if (b->kind == NVN_RB_SAMPT) return (unsigned)reg < NTEX ? bound_samp_id(bound_handle(S.tex[nvn_stage][reg])) : 0;
    return (unsigned)reg < 128 ? (int)(bound_handle(S.samp[nvn_stage][reg]) >> 20) : 0;
}
static inline int bind_sid(int nvn_stage, const nvn_rbind *b) {
    int reg = b->reg;
    if (b->kind == NVN_RB_SAMPU) return sampu_id(nvn_stage, b, -1);
    if (b->kind == NVN_RB_SAMPI) return reg ? reg + S.samp_base : SAMP_POOL_ZERO;
    if ((unsigned)nvn_stage >= NVN_RESOURCE_STAGES) return 0;
    if (b->kind == NVN_RB_SAMPT) return (unsigned)reg < NTEX ? bound_samp_id(bound_handle(S.tex[nvn_stage][reg])) : 0;
    return (unsigned)reg < 128 ? (int)(bound_handle(S.samp[nvn_stage][reg]) >> 20) : 0;
}
// Whether a draw of sh binds a sampler with a twin (dmsh_rewrite.py border_emu, nvn_border.h), whose samples it must correct: then its pipeline keeps the corrections (pso_key.border),
// otherwise it is specialized without them (fn_off). Inspect the registered parameters: the pipeline is chosen before encode_args creates Metal samplers, including their twins
// DM_NVN_BORDER_KEEP=1 keeps the corrections in every pipeline (diagnostic: a wrong border colour with the specialization, or its cost: ab with DM_AB)
static struct { const void *sh; uint64_t agen, fgen, rgen; int need, nsid; int sids[8]; } g_bdc[NVN_RESOURCE_STAGES];
static int g_border_keep = -1;
static __attribute__((noinline)) int border_keep_init(void) { g_border_keep = sw_mode("DM_NVN_BORDER_KEEP", 0); return g_border_keep; }
static inline int border_keep_on(void) {
    int k = __builtin_expect(g_border_keep >= 0, 1) ? g_border_keep : border_keep_init();
    return __builtin_expect(k != 0, 0) ? sw_on(k) : 0;
}
static int border_need(__unsafe_unretained NvShader *sh, int nvn_stage) {
    if (sh && sh->rf.border && border_keep_on()) return 1;
    if (!sh || !sh->rf.border || !atomic_load_explicit(&g_border_any, memory_order_relaxed)) return 0;
    int can_memo = (unsigned)nvn_stage < NVN_RESOURCE_STAGES && pc_tp() == g_pc_rep_tp;
    if (can_memo && !sh->bd_sampu) {
        int has = 0;
        for (int i = 0; i < sh->rf.nb; i++) if (sh->rf.b[i].bw && sh->rf.b[i].kind == NVN_RB_SAMPU) { has = 1; break; }
        sh->bd_sampu = has ? 2 : 1;
    }
    int memo = can_memo && sh->bd_sampu == 1;
    uint64_t rgen = can_memo ? (g_sub_reg_gen ? g_sub_reg_gen : atomic_load_explicit(&g_reg_gen, memory_order_acquire)) : 0;
    uint64_t fgen = can_memo ? fbc_gen_sub() : 0;
    const void *shp = (__bridge const void *)sh;
    if (memo && g_bdc[nvn_stage].sh == shp && g_bdc[nvn_stage].agen == g_args_gen[nvn_stage] && g_bdc[nvn_stage].fgen == fgen && g_bdc[nvn_stage].rgen == rgen)
        return g_bdc[nvn_stage].need;
    if (can_memo && sh->bd_sampu == 2) {
        int sids[8], ns = 0, ok = 1;
        for (int i = 0; i < sh->rf.nb; i++) {
            const nvn_rbind *b = &sh->rf.b[i];
            if (!b->bw || (b->kind != NVN_RB_SAMP && b->kind != NVN_RB_SAMPT && b->kind != NVN_RB_SAMPU && b->kind != NVN_RB_SAMPI)) continue;
            if (ns >= 8) { ok = 0; break; }
            sids[ns++] = bind_sid(nvn_stage, b);
        }
        if (ok && g_bdc[nvn_stage].sh == shp && g_bdc[nvn_stage].rgen == rgen && g_bdc[nvn_stage].nsid == ns && (!ns || !memcmp(g_bdc[nvn_stage].sids, sids, (size_t)ns * sizeof *sids)))
            return g_bdc[nvn_stage].need;
        int need = 0;
        if (ok) {
            os_unfair_lock_lock(&g_rmu);
            for (int k_ = 0; k_ < ns && !need; k_++) {
                int sid = sids[k_];
                if (sid > 0 && sid < g_nsreg && g_sreg_ok[sid]) {
                    const samp_par *p = &g_sreg[sid]; int bn, bw; float k[4]; const uint8_t wrap[3] = {p->ws, p->wt, p->wr};
                    need = nvn_border(p->border, wrap, p->reduction, &bn, &bw, k);
                }
            }
            os_unfair_lock_unlock(&g_rmu);
            g_bdc[nvn_stage].sh = shp; g_bdc[nvn_stage].agen = 0; g_bdc[nvn_stage].fgen = 0; g_bdc[nvn_stage].rgen = rgen; g_bdc[nvn_stage].need = need; g_bdc[nvn_stage].nsid = ns;
            if (ns) memcpy(g_bdc[nvn_stage].sids, sids, (size_t)ns * sizeof *sids);
            return need;
        }
    }
    int need = 0;
    os_unfair_lock_lock(&g_rmu);
    for (int i = 0; i < sh->rf.nb && !need; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        if (!b->bw || (b->kind != NVN_RB_SAMP && b->kind != NVN_RB_SAMPT && b->kind != NVN_RB_SAMPU && b->kind != NVN_RB_SAMPI)) continue;
        int sid = bind_sid(nvn_stage, b);
        if (sid > 0 && sid < g_nsreg && g_sreg_ok[sid]) {
            const samp_par *p = &g_sreg[sid]; int bn, bw; float k[4]; const uint8_t wrap[3] = {p->ws, p->wt, p->wr};
            need = nvn_border(p->border, wrap, p->reduction, &bn, &bw, k);
        }
    }
    os_unfair_lock_unlock(&g_rmu);
    if (memo) { g_bdc[nvn_stage].sh = shp; g_bdc[nvn_stage].agen = g_args_gen[nvn_stage]; g_bdc[nvn_stage].fgen = fgen; g_bdc[nvn_stage].rgen = rgen; g_bdc[nvn_stage].need = need; g_bdc[nvn_stage].nsid = -1; }
    return need;
}
// pso_key.border of a draw of pr in the current state (pso_key_fill): the draw fetches its pipeline again when this changes (draw_)
static inline int prog_border(__unsafe_unretained NvProg *pr) {
    if (__builtin_expect(!atomic_load_explicit(&g_border_any, memory_order_relaxed) && !border_keep_on(), 1)) return 0;
    __unsafe_unretained NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    return (vs && vs->rf.border && border_need(vs, vs->stage)) || (fs && fs->rf.border && border_need(fs, 1));
}
// A table of the handles in one of the game's uniform buffers, which a shader indexes at run time (element k = the handle at off + 8k): nothing tells how many the game keeps there, and the argument
// buffer has one pointer for it, so the table is as long as the last handle the buffer holds. Kirby Air Riders keeps 197 handles up to element 392 in a 4,096-element buffer, and 34,000 textures
// registered: only those a table names are made here, where pool_gpu's walk over every ID took 16 GB and most of the frame. A table is looked at again in each pass, in each submission (a compute-only
// submission keeps the last pass's serial), and after a write queued in this submission over its bytes (htab_written: an inline update an open pass defers, a copy, a fill), and rebuilt when the handles
// or the registered IDs have changed: into a fresh slice of the submission's frame arena (arena_take_u), as commands already encoded hold the old one and separate MTLBuffers churn the residency set
// (Hogwarts Legacy builds ~1,800 small tables/s). Resolved elements stay cached on the CPU across submissions so an unchanged table re-emits into the new submission's arena without re-resolving handles
// or bumping g_psnap_gen. The read bitmap's address stays 0: the translator marks no read of a table (dmsh_reflect.py pool_arrays). Caller holds g_rmu, as for pool_gpu
#define HTAB_SNAPS 64
typedef struct { __unsafe_unretained id<MTLBuffer> buf; uint64_t gpu, epoch, reg, sgen, pass, sub, sub_trans, trans_gen, addr; int npend; uint8_t *copy; uint64_t *ser, *elems; uint32_t *lead; uint32_t bytes, cap, ecap, lcap, n; int samp, dtt, dpf, tb, sb, c2s, valid; } htab_snap;   // ser: each element's texture serial, for fb_texu_reads; epoch: g_arena_epoch of buf/gpu; sub, npend: the submission and its queued writes (g_npend) when the handles were last read
// A write queued since the table's handles were last read lands on [a, b) (or cannot be told). Only the writes since are scanned (pend_since), so games that update another uniform block before
// every draw keep the table without reading it again
static int htab_written(const htab_snap *p, uint64_t a, uint64_t b) {
    if (g_pend_over) return 1;
    if (p->npend == g_npend || b <= a) return 0;
    return pend_since(a, b, p->npend, g_ubp_idx) != 0;
}
static htab_snap g_htab[HTAB_SNAPS], *g_htab_last; static unsigned g_htab_next;
static uint64_t g_stat_htab_builds, g_stat_htab_reads; static double g_stat_htab_ms;   // reads: the handles read again (a new pass or submission, or a write over them)
static void htab_emit(htab_snap *p) {
    size_t metadata = !p->samp && p->dtt == (uint8_t)MTLTextureTypeTextureBuffer ? 4 * (size_t)(p->n + 1) : 0;
    size_t tbytes = DMSH_POOL_HEAD + 8 * (size_t)(p->n + 1) + metadata;
    __unsafe_unretained id<MTLBuffer> buf = nil;
    arena_at at = arena_take_u(tbytes, &buf);
    uint8_t *c = at.cpu;
    memset(c, 0, DMSH_POOL_HEAD);
    *(uint32_t *)(void *)c = p->n;
    *(uint32_t *)(void *)(c + DMSH_POOL_BIAS) = metadata ? DMSH_POOL_HEAD + 8u * (p->n + 1) : 0;
    memcpy(c + DMSH_POOL_HEAD, p->elems, 8 * (size_t)(p->n + 1));
    if (metadata) memcpy(c + DMSH_POOL_HEAD + 8 * (size_t)(p->n + 1), p->lead, metadata);
    p->buf = buf; p->gpu = at.gpu; p->epoch = g_arena_epoch;
}
static uint64_t htab_gpu(int stage, const nvn_rbind *b, __unsafe_unretained id<MTLBuffer> *out) {
    int samp = b->kind == NVN_RB_SAMPH, reg = b->reg;
    const p_bind_buf *u = reg < 16 ? &S.ubo[stage][reg] : NULL;
    uint64_t addr = u ? u->addr + b->off : 0, rg = atomic_load(&g_reg_gen), sg = atomic_load(&g_ser_gen);
    uint32_t bytes = u && u->addr && u->size > b->off ? (uint32_t)MIN(u->size - b->off, 65536u) & ~7u : 0;
    enum { SAMP_FROM_UBO_HANDLES = -2 };
    int c2s = samp && b->soff && b->sreg == DMSH_SREG_C2 ? sampu_id(stage, b, 0) : SAMP_FROM_UBO_HANDLES;
    htab_snap *p = NULL, *free_ = NULL;
    for (int i = 0; i < HTAB_SNAPS && !p; i++) { htab_snap *q = &g_htab[i];
        if (!q->valid) { if (!free_) free_ = q; }
        else if (q->addr == addr && q->samp == samp && q->dtt == b->dtt && q->dpf == b->dpf && q->tb == S.tex_base && q->sb == S.samp_base && q->c2s == c2s) p = q; }
    int stale_trans = p && ((p->sub_trans && p->sub_trans != g_sub_serial) || (p->trans_gen && p->trans_gen != g_treg_trans_gen));
    if (p && p->epoch == g_arena_epoch && p->pass == g_pass.serial && p->sub == g_sub_serial && p->reg == rg && p->sgen == sg && !stale_trans && p->bytes == bytes && !htab_written(p, addr, addr + bytes)) { p->npend = g_npend; g_htab_last = p; *out = p->buf; return p->gpu; }
    static uint8_t now[65536]; g_stat_htab_reads++;
    for (uint32_t i = 0; i < bytes; i += 4096) ubo_read(stage, reg, b->off + i, MIN(bytes - i, 4096u), now + i);
    if (p && p->reg == rg && p->sgen == sg && !stale_trans && p->bytes == bytes && (!bytes || !memcmp(p->copy, now, bytes))) {
        // Kept for a new pass or submission: its handles are uses as a binding's are (tu_pass), and no shader marks a read of a table
        if (!samp) {
            const uint32_t *hw = (const uint32_t *)now;
            for (uint32_t k = 0; k < p->n; k++) { int tid = ubo_tex_id(hw[k * 2]); if (tid >= 0 && tid < g_ntreg) g_treg[tid].used = g_tu_now; }
        }
        if (p->epoch != g_arena_epoch) htab_emit(p);
        p->pass = g_pass.serial; p->sub = g_sub_serial; p->npend = g_npend; g_htab_last = p; *out = p->buf; return p->gpu; }
    uint64_t t0 = mach_absolute_time();
    if (!p) {
        p = free_ ? free_ : &g_htab[g_htab_next++ % HTAB_SNAPS];
        uint8_t *keep = p->copy; uint64_t *ks = p->ser, *ke = p->elems; uint32_t *kl = p->lead;
        uint32_t cap = p->cap, ecap = p->ecap, lcap = p->lcap;
        *p = (htab_snap){0};
        p->copy = keep; p->ser = ks; p->elems = ke; p->lead = kl; p->cap = cap; p->ecap = ecap; p->lcap = lcap;
    }
    uint32_t n = 0; const uint32_t *w = (const uint32_t *)now;
    for (uint32_t k = bytes / 8; k > 0 && !n; k--) if (w[(k - 1) * 2]) n = k;
    uint64_t dummy = samp ? dummy_samp_rid() : (dummy_tex(b->dtt, b->dpf) ? g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3] : 0);
    if (p->cap < bytes || !p->copy) { free(p->copy); free(p->ser); uint32_t nc = bytes ? bytes : 8; p->copy = realloc_or_die(NULL, nc, "handle table copy"); p->ser = realloc_or_die(NULL, nc, "handle table serials"); p->cap = nc; }
    int is_tbuf = !samp && b->dtt == (uint8_t)MTLTextureTypeTextureBuffer;
    size_t metadata = is_tbuf ? 4 * (size_t)(n + 1) : 0;
    static uint64_t e[8193]; static uint32_t lead[8193];
    if (is_tbuf) memset(lead, 0, metadata);
    int has_sub_trans = 0, has_ret_trans = 0;
    for (uint32_t k = 0; k < n; k++) { uint64_t r = 0; p->ser[k] = 0;
        if (samp) { int sid = c2s == SAMP_FROM_UBO_HANDLES ? ubo_samp_id(w[k * 2]) : c2s;
            if (samp_known(sid) && samp_fast(sid)) {
                int tid = (atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) || (sid > 0 && g_srid_g[sid])) ? ubo_tex_id(w[k * 2]) : -1;
                if (tid >= 0 && treg_is_rect(tid)) { uint64_t ru = 0; r = samp_rect(sid, 0, &ru) ? ru : samp_rid(sid); }
                else r = (tid >= 0 && sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) ? g_srid_g[sid] : samp_rid(sid);
            } }
        else { int tid = ubo_tex_id(w[k * 2]); if (tid >= 0 && tid < g_ntreg && g_treg[tid].ok && !g_treg[tid].gone && (g_treg[tid].view || tex_storage_live(&g_treg[tid].t))) {   // as for the samplers: other data, not a handle
                void *tv = NULL; uint8_t vtt = 0; uint64_t tr = tex_fast_rid_meta(tid, &tv, &vtt, NULL); __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
                if (t && !treg_fam_valid(tid, t)) { t = nil; tr = 0; }
                if (t && vtt != b->dtt) { uint64_t r2 = 0; t = tex_fit_view(tid, t, (MTLTextureType)b->dtt, &r2); tr = t ? r2 : 0; }   // a handle the shader does not pick here may be another kind
                if (t && is_tbuf) lead[k] = tbuf_lead(tid, t);
                if (t) { if (__builtin_expect(g_res_check_on, 0)) res_check(t, "htab_gpu", tid); r = tr; p->ser[k] = g_treg[tid].t.serial;
                    if (g_treg[tid].retired) { if (g_treg[tid].transient_sub == g_sub_serial) has_sub_trans = 1; else has_ret_trans = 1; } } } }
        e[k] = r ? r : dummy; }
    e[n] = dummy;
    if (bytes) memcpy(p->copy, now, bytes);
    // Registrations come many times a frame and rarely touch a table: the same elements keep the table (and its slice in the current submission, or re-emit into a new submission's arena)
    if (p->valid && p->n == n && !memcmp(p->elems, e, 8 * (size_t)(n + 1))
        && (!metadata || (p->lead && !memcmp(p->lead, lead, metadata)))) {
        if (p->epoch != g_arena_epoch) htab_emit(p);
        p->reg = rg; p->sgen = sg; p->pass = g_pass.serial; p->sub = g_sub_serial;
        p->sub_trans = has_sub_trans ? g_sub_serial : 0; p->trans_gen = has_ret_trans ? g_treg_trans_gen : 0;
        p->npend = g_npend; p->bytes = bytes; g_htab_last = p; *out = p->buf; return p->gpu; }
    uint32_t need_e = n + 1;
    if (p->ecap < need_e) { free(p->elems); p->elems = realloc_or_die(NULL, 8 * (size_t)need_e, "handle table elements"); p->ecap = need_e; }
    memcpy(p->elems, e, 8 * (size_t)need_e);
    if (metadata) {
        if (!p->lead || p->lcap < need_e) { free(p->lead); p->lead = realloc_or_die(NULL, 4 * (size_t)need_e, "handle table leads"); p->lcap = need_e; }
        memcpy(p->lead, lead, metadata);
    }
    p->reg = rg; p->sgen = sg; p->pass = g_pass.serial; p->sub = g_sub_serial;
    p->sub_trans = has_sub_trans ? g_sub_serial : 0; p->trans_gen = has_ret_trans ? g_treg_trans_gen : 0;
    p->npend = g_npend; p->addr = addr; p->bytes = bytes; p->n = n; p->samp = samp; p->dtt = b->dtt; p->dpf = b->dpf; p->tb = S.tex_base; p->sb = S.samp_base; p->c2s = c2s; p->valid = 1;
    htab_emit(p);
    g_psnap_gen++;
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    double ms = (double)(mach_absolute_time() - t0) * tb.numer / tb.denom / 1e6; g_stat_htab_ms += ms;
    if (g_stat_htab_builds++ < 16 || g_stat_htab_builds % 1000 == 0)
        MLOG("table of a uniform buffer's handles: %s of %u elements from slot %d +%#x, built in %.3f ms (%llu builds, %.0f ms in all, %llu reads)", samp ? "samplers" : "textures", n, reg, b->off, ms, (unsigned long long)g_stat_htab_builds, g_stat_htab_ms, (unsigned long long)g_stat_htab_reads);
    g_htab_last = p; *out = p->buf; return p->gpu;
}
static uint32_t g_dispatch_dim[3];   // the current dispatch's workgroup counts (driver segment c0 + 0x200 for compute, and c0 + 4 on NVN2)
static int g_dispatch_ind;           // 1 while encoding an indirect compute dispatch (c0 needs a fresh unshared block for the GPU-copied grid dimensions)
static uint32_t g_mtk_dim[3];        // the current mesh draw's grid counts (driver segment c0 + DMSH_C0_MESH_DIM on NVN2)
static void *g_mtk_c0_buf; static uint64_t g_mtk_c0_gpu; static uint8_t *g_mtk_c0_cpu;   // pre-allocated c0 whose +DMSH_C0_MESH_DIM mdx_mask filled on GPU for an indirect 3D mesh draw
static uint32_t g_draw_binst;   // the current draw's base instance (draw), for c0 + 0x644
static __unsafe_unretained id<MTLBuffer> g_c0_dim_buf; static size_t g_c0_dim_off;   // where encode_args put them for this dispatch (nil: the shader reads no c0); an indirect dispatch copies its GPU-written counts there
// The pixel stage's sample position rows of c0, for the current pass's sample count. GLSLC lowers gl_SamplePosition (and interpolation at a sample) to a byte of a table at 0x620,
// indexed by the sample index (PIXLD.MYINDEX) and the pixel's place in a location grid: index = ((((y & w) << z) + (x & z)) << log2 samples) + (sample & mask), with
// {mask, log2 samples, z, w} at 0x630; each byte holds the sample's x (low nibble) and y (high nibble) in 1/16 pixel. Metroid Prime Remastered's G-buffer shaders pack it into an
// integer target (30 of its pixel shaders read it); left at 0, every sample sat in the pixel's corner instead of its centre (0x88 for one sample). Metal rasterizes at its default
// positions, the same for every pixel, so the grid masks stay 0 and the table holds those positions. Only one sample was met: the nibble order for several is the hardware's
// (nouveau's sample locations), not seen in a game.
// NVN2's table (ounce) holds each nibble as a signed offset from the pixel centre instead (the corner form with bit 3 flipped, so 0x00 for one sample): its shaders either
// flip it back before use (PRAGMATA's 154 sample position readers: (byte ^ 0x88) nibbles / 16 - 0.5, added to the pixel centre) or pass the nibbles as they are to IPA's
// offset, which is signed from the centre (its pixel shader 4a9d4507eea6c837; Mesa NAK's load_barycentric_offset subtracts the half pixel from its corner table for the same
// operand). With the corner form there, every sample position read half a pixel up and left. Whether NVN1's table is the same was not checked (Metroid Prime Remastered
// only stores the byte): open
static void c0_sample_rows(uint8_t *d, uint32_t samples, int ounce) {
    static uint8_t table[2][17][DMSH_C0_SAMPLE_BYTES]; static uint32_t made[2];   // per driver and sample count, made on first use
    if (samples < 1 || samples > DMSH_C0_SAMPLE_BYTES) samples = 1;
    ounce = !!ounce;
    if (!(made[ounce] >> samples & 1)) {
        uint8_t *t = table[ounce][samples];
        if (samples == 1) t[0] = 0x88;
        else { MTLSamplePosition pos[DMSH_C0_SAMPLE_BYTES]; [g_dev getDefaultSamplePositions:pos count:samples];
               for (uint32_t i = 0; i < samples; i++) t[i] = (uint8_t)(((int)(pos[i].x * 16) & 15) | ((int)(pos[i].y * 16) & 15) << 4); }
        if (ounce) for (uint32_t i = 0; i < samples; i++) t[i] ^= 0x88;
        made[ounce] |= 1u << samples;
    }
    uint32_t info[4] = { samples - 1, (uint32_t)__builtin_ctz(samples), 0, 0 };
    memcpy(d + DMSH_C0_SAMPLE_TABLE, table[ounce][samples], DMSH_C0_SAMPLE_BYTES); memcpy(d + DMSH_C0_SAMPLE_INFO, info, sizeof info);
}
static uint64_t g_geo_bind[5];
// Which game shaders a failed command buffer encoded. A GPU fault's error names no pass or shader (Metal 4's commit feedback has only the error and two times), and a fault does not always stop
// the game (Splatoon Raiders, issue #1289: survivable page faults every minute or so before the fatal one), so what the failures have in common narrows the suspects. Each command buffer keeps the
// list of the shaders it encoded, each once. On an error this command buffer caused, the list is printed, then the shaders of all such failures so far, most often failed first, each as
// `key failed/ran`: in how many failed command buffers, of how many that encoded it. A shader that runs everywhere has a low ratio. Counts rather than an intersection: one failure with another
// cause would empty an intersection for good. A victim of another's fault and a submission refused after one ran nothing of their own and do not count. The list leaves out the host's own passes
// and the kernels of geometry emulation, so a fault there shows no shader standing out. Only the submit thread adds to the list; the feedback handlers print, under g_cbs_mu
enum { CBS_KEY = sizeof ((NvShader *)0)->key, CBS_SHOW = 200, CBS_RANK = 30, CBS_REPORTS = 16 };
typedef struct { char key[CBS_KEY]; uint32_t runs; } cbs_ent;   // runs: command buffers that had encoded it, this one included
struct cbs_list { uint32_t n, nz; char z[ZA_SHOW][ZA_TEXT]; cbs_ent e[]; };   // nz, z: its zero GPU addresses (za_note), the first ZA_SHOW of them
typedef struct { char key[CBS_KEY]; uint32_t failed, runs; } cbs_tally_ent;
static cbs_ent *g_cbs; static uint32_t g_cbs_n, g_cbs_cap; static uint64_t g_cbs_serial = 1;
static pthread_mutex_t g_cbs_mu = PTHREAD_MUTEX_INITIALIZER; static cbs_tally_ent *g_cbs_tally; static uint32_t g_cbs_tally_n, g_cbs_tally_cap; static uint64_t g_cbs_failures;
static __attribute__((noinline, cold)) void cbs_note_slow(__unsafe_unretained NvShader *sh) {
    sh->cbs_seen = g_cbs_serial; sh->cbs_runs++;
    if (g_cbs_n == g_cbs_cap) { g_cbs_cap = g_cbs_cap ? g_cbs_cap * 2 : 256; g_cbs = realloc_or_die(g_cbs, g_cbs_cap * sizeof *g_cbs, "the command buffer's shader list"); }
    cbs_ent *e = &g_cbs[g_cbs_n++]; memcpy(e->key, sh->key, CBS_KEY); e->runs = sh->cbs_runs;
}
static inline __attribute__((always_inline)) void cbs_note(__unsafe_unretained NvShader *sh) {
    if (__builtin_expect(sh->cbs_seen != g_cbs_serial, 0)) cbs_note_slow(sh);
}
static cbs_list *cbs_take(void) {   // the list of the command buffer about to be committed; the next one starts empty
    cbs_list *l = malloc(sizeof *l + g_cbs_n * sizeof *g_cbs);
    if (l) { l->n = g_cbs_n; if (g_cbs_n) memcpy(l->e, g_cbs, g_cbs_n * sizeof *g_cbs); l->nz = g_za_n; memcpy(l->z, g_za, (g_za_n < ZA_SHOW ? g_za_n : ZA_SHOW) * sizeof g_za[0]); }
    g_cbs_n = 0; g_cbs_serial++; g_za_n = 0;
    return l;
}
static int cbs_tally_cmp(const void *pa, const void *pb) {   // most often failed first, then the rarer
    const cbs_tally_ent *x = pa, *y = pb;
    return x->failed != y->failed ? (x->failed > y->failed ? -1 : 1) : x->runs != y->runs ? (x->runs < y->runs ? -1 : 1) : strcmp(x->key, y->key);
}
static void cbs_tally_add(const cbs_list *l) {   // caller holds g_cbs_mu
    for (uint32_t i = 0; i < l->n; i++) { cbs_tally_ent *t = NULL;
        for (uint32_t k = 0; k < g_cbs_tally_n && !t; k++) if (!strcmp(g_cbs_tally[k].key, l->e[i].key)) t = &g_cbs_tally[k];
        if (!t) {
            if (g_cbs_tally_n == g_cbs_tally_cap) { g_cbs_tally_cap = g_cbs_tally_cap ? g_cbs_tally_cap * 2 : 256; g_cbs_tally = realloc_or_die(g_cbs_tally, g_cbs_tally_cap * sizeof *g_cbs_tally, "the failed command buffers' shader counts"); }
            t = &g_cbs_tally[g_cbs_tally_n++]; memcpy(t->key, l->e[i].key, CBS_KEY); t->failed = 0; }
        t->failed++; t->runs = l->e[i].runs; }
}
static void cbs_report(const cbs_list *l, const char *where, uint64_t nth) {   // caller holds g_cbs_mu
    uint32_t show = l->n < CBS_SHOW ? l->n : CBS_SHOW, rank = g_cbs_tally_n < CBS_RANK ? g_cbs_tally_n : CBS_RANK;
    size_t room = (show + rank) * (CBS_KEY + 24) + 64; char *b = malloc(room), *e = b; if (!b) return;
    *b = 0; for (uint32_t i = 0; i < show; i++) e += snprintf(e, room - (size_t)(e - b), "%s%s", i ? " " : "", l->e[i].key);
    if (l->n > show) snprintf(e, room - (size_t)(e - b), " and %u more", l->n - show);
    MLOG("[RED] game shaders of failed command buffer #%llu (%s): %u: %s", (unsigned long long)nth, where, l->n, l->n ? b : "none");
    qsort(g_cbs_tally, g_cbs_tally_n, sizeof *g_cbs_tally, cbs_tally_cmp);
    e = b; *b = 0; for (uint32_t i = 0; i < rank; i++) e += snprintf(e, room - (size_t)(e - b), "%s%s %u/%u", i ? ", " : "", g_cbs_tally[i].key, g_cbs_tally[i].failed, g_cbs_tally[i].runs);
    MLOG("[RED] game shaders by failed/ran over %llu failed of %llu command buffers: %s", (unsigned long long)nth, (unsigned long long)g_cbs_serial - 1, rank ? b : "none");
    free(b);
    // what the host handed it as a GPU address below ZA_LOW (za_check): none says the zero base a fault at a low address read was not one of those (a table slot the host never set, a host pass's own table, or an address the shader computed)
    MLOG("[RED] zero GPU addresses in failed command buffer #%llu: %u%s%s%s%s%s%s%s%s (%llu in the run)", (unsigned long long)nth, l->nz, l->nz ? ": " : " (none)",
         l->nz > 0 ? l->z[0] : "", l->nz > 1 ? "; " : "", l->nz > 1 ? l->z[1] : "", l->nz > 2 ? "; " : "", l->nz > 2 ? l->z[2] : "", l->nz > 3 ? "; " : "", l->nz > 3 ? l->z[3] : "", (unsigned long long)g_za_total);
}
static void cbs_feedback(cbs_list *l, NSError *err, const char *where) {   // from a command buffer's feedback handler; owns l
    if (err && l && !gpu_err_only_victim(err, 1, 0)) {
        pthread_mutex_lock(&g_cbs_mu);
        uint64_t nth = ++g_cbs_failures;
        cbs_tally_add(l);
        if (nth <= CBS_REPORTS) cbs_report(l, where, nth);
        pthread_mutex_unlock(&g_cbs_mu);
    }
    free(l);
}
// A uniform slot bound shorter than its shader reads it at fixed offsets (nvn_rbind.fixw, the translator's count): Maxwell gives 0 for a read past a constant buffer's size, and games
// rely on it. Metal has no bounds, so the binding's bytes go into an arena block with zeros up to the end of those reads, and the slot points there. Checked once a binding, where the
// translator used to compare every read with the size (GitHub issue #2066: a fifth of the GPU's time in Donkey Kong Bananza); a read at a computed offset is still compared in the
// shader (NVN_RB_CBSIZE). The bytes are the ones the slot would have pointed at: the deferred updates' when they cover the binding, a partly updated block's copy, else the memory.
// Paper Mario: The Thousand-Year Door binds 16 bytes to a slot read up to byte 0x930, and the GPU hung on the light count it read at 0x900 (GitHub issue #1860)
// The size that bounds a slot is the one the console's driver gives the GPU, the bound size rounded up to 256 bytes (ub_bound): nvnCommandBufferBindUniformBuffer writes
// (size + 0xff) & ~0xff in NVN1's driver (method 0x8e0) and ((size + 0xff) >> 8) << 20 in NVN2's (method 0xe02), so a read between the bound size and the next multiple of 256
// gives the memory there, not 0. Ocarina of Time binds 16, 64, 144, 192, 464, 976, 16,960 and 41,600 bytes (GitHub issue #2218). live: the bytes of the binding that are
// readable, its rounded size where the pool reaches that far
static inline uint64_t ub_bound(uint64_t size) { return (size + 255) & ~UINT64_C(255); }
// Per-stage, per-slot GPU-copied zero-padded uniform buffer prepared before an encoder opens (when a short-bound CBUF has an opaque GPU writer and cannot be copied on the CPU).
typedef struct {
    uint64_t addr, live, need, sub, epoch, wr_other, ubd_ver, gpu;
    uint32_t pend_gen, sbw_gen;
    int npend;
    __unsafe_unretained id<MTLBuffer> buf;
} ub_pad_prep_t;
static ub_pad_prep_t g_ubpad_prep[NVN_RESOURCE_STAGES][16];
static uint64_t g_ubpad_blits;

static inline uint64_t ub_pad_live(uint64_t addr, uint64_t size, void *mb) {
    uint64_t bnd = ub_bound(size);
    void *rb; uint64_t ro, rg;
    return size && bnd <= UINT64_MAX - addr && mtl_gpu_addr(addr, bnd, &rb, &ro, &rg) && rb == mb ? bnd : size;
}
static inline const ub_pad_prep_t *ub_pad_prep_find(int st, int reg, uint64_t lo, uint64_t live, uint32_t need) {
    if ((unsigned)st >= NVN_RESOURCE_STAGES || (unsigned)reg >= 16) return NULL;
    const ub_pad_prep_t *e = &g_ubpad_prep[st][reg];
    if (e->buf && e->sub == g_sub_serial && e->epoch == g_arena_epoch && e->addr == lo && e->live == live && e->need == need &&
        e->pend_gen == g_pend_gen && e->npend == g_npend && e->sbw_gen == g_sbw_gen && e->ubd_ver == g_ubd_ver &&
        e->wr_other == g_wr_epoch - g_ubpad_blits) return e;
    return NULL;
}
// Reconstruct [lo, lo + live) on the CPU when no opaque GPU writer overlaps it (clean memory, deferred OP_UPDATE_UB covering the full live span, or pure OP_UPDATE_UB via ubp_get).
// When d == NULL, probes eligibility (warming ubp_get's shadow cache when used) without writing.
static int ub_pad_cpu_fill(uint64_t lo, uint64_t live, const uint8_t *mem, uint8_t *d) {
    if (!live) return 1;
    if (live > UINT64_MAX - lo) return 0;
    uint64_t hi = lo + live;
    if (nvn_sparse_read_alias(lo, hi)) return 0;
    if (!g_sbw_over && !sbw_hits(lo, hi) && !hw_sub_hits(lo, hi)) {
        if (g_nubd && ubd_hits(lo, hi) && ubd_covers(lo, hi)) {
            if (d) {
                for (int i = 0; i < g_nubd; i++) {
                    const ubd_ent *e = &g_ubd[i];
                    uint64_t a = e->lo > lo ? e->lo : lo, b = e->hi < hi ? e->hi : hi;
                    if (a < b) memcpy(d + (a - lo), (const uint8_t *)e->buf.contents + e->off + (a - e->lo), (size_t)(b - a));
                }
            }
            return 1;
        }
        if (pend_hits(lo, live) || (g_nubd && ubd_hits(lo, hi)) || gw_live(lo, hi)) {
            uint64_t g; const uint8_t *c;
            if (ubp_get(lo, hi, &g, &c)) {
                if (d) { ubc_wait(g_ubp_ready); memcpy(d, c, (size_t)live); }
                return 1;
            }
            return 0;
        }
        if (mem && nvn_host_readable(lo, live)) {
            if (d) {
                ubq_slot *qs = (g_ubq_cur_tab && mtl_ub_snap_mode() >= 2 && live <= UBQ_MAX) ? ubq_find_clean(lo, live) : NULL;
                memcpy(d, qs ? qs->cpu : mem, (size_t)live);
            }
            return 1;
        }
    }
    return 0;
}
static uint64_t ub_pad_gpu_copy(int st, int reg, uint64_t lo, uint64_t live, uint32_t need, id<MTLBuffer> src, uint64_t mo, __strong id<MTLBuffer> *buf) {
    id<MTLBuffer> ab = nil;
    arena_at at = arena_take(need, &ab);
    memset(at.cpu + live, 0, need - (size_t)live);
    if (live) {
        enc_b_copy_buffer(blit_buf(lo, lo + live, 0, 0), src, mo, ab, at.off, live);
        g_ubpad_blits++;
        if (st == 5) g_dsp_game_bar = 1;   // dispatch_enc_cs shares g_blit: order the compute dispatch after this copy into the arena block
    }
    if ((unsigned)st < NVN_RESOURCE_STAGES && (unsigned)reg < 16) {
        g_ubpad_prep[st][reg] = (ub_pad_prep_t){lo, live, need, g_sub_serial, g_arena_epoch, g_wr_epoch - g_ubpad_blits, g_ubd_ver, at.gpu, g_pend_gen, g_sbw_gen, g_npend, ab};
    }
    if (buf) *buf = ab;
    return at.gpu;
}
static void ub_pad_log_once(NvShader *sh, int st, int reg, const p_bind_buf *u, uint64_t live, uint32_t need) {
    uint64_t n = ++g_ub_short;
    if (!(sh->logged & 16)) { sh->logged |= 16; static int nlog; if (nlog++ < 16) MLOG("uniform slot %d of shader %s (stage %d) is bound with %llu bytes (%llu readable, a multiple of 256) and read up to byte %u at fixed offsets: it is encoded with zeros past those (%llu such encodes so far)", reg, sh->key, st, (unsigned long long)u->size, (unsigned long long)live, need, (unsigned long long)n); }
}
// Prepare any short-bound uniform buffers of sh whose live bytes have an opaque GPU writer (or cannot be copied on the CPU) via a GPU blit before the draw's or dispatch's encoder opens.
// When prepare == 0, reports whether any GPU blit would be needed without touching encoders.
static __attribute__((noinline)) void ub_fix_init_sh(__unsafe_unretained NvShader *sh) {
    uint8_t n = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        // ub_bound(size) >= 256 for any non-zero binding, so fixw <= 64 (<= 256 bytes) can never be short-bound.
        if (b->kind == NVN_RB_CBUF && b->fixw > 64 && b->reg < 16 && n < 16) {
            uint32_t words = b->fixw > 16384 ? 16384 : b->fixw;
            uint32_t need = 4u * words;
            sh->ub_fix_reg[n] = (uint8_t)b->reg;
            sh->ub_fix_short256[n] = (uint8_t)((need - 1u) >> 8);
            sh->ub_fix_words[n] = (uint16_t)words;
            n++;
        }
    }
    sh->ub_fix_n = n;
    sh->ub_fix_init = 1;
}
// Per-submission direct-mapped cache for CPU-filled zero-padded short uniform bindings (ub_padded / ub_padded_prepare_sh_slow):
// shaders with dynamic indexing into a constant bank read up to 64 KiB from a small bound UBO across hundreds of draws per frame;
// reusing the padded arena block while no GPU/CPU write invalidates it avoids repeated 64 KiB arena allocations, __bzero calls, and per-draw prepare probes.
enum { UBP_PAD_N = 128 };
static uint64_t g_ubs_gen;
static struct {
    uint64_t lo, size, live, pgen, sub, epoch, ubs_gen, sbw_gen, pend_gen, ubd_ver, fence, gpu;
    const void *ubq;
    uint32_t need;
    int npend, nhw_sub;
    __unsafe_unretained id<MTLBuffer> buf;
} g_ubp_pad[UBP_PAD_N];
static inline unsigned ub_pad_cache_slot(uint64_t lo, uint64_t size, uint32_t need) {
    return (unsigned)(((lo >> 8) ^ (lo >> 21) ^ (size >> 4) ^ (need >> 6)) & (UBP_PAD_N - 1));
}
static inline __typeof__(g_ubp_pad[0]) *ub_pad_cache_find(uint64_t lo, uint64_t size, uint32_t need, uint64_t pgen) {
    if (__builtin_expect(g_sbw_over || g_pend_over, 0)) return NULL;
    __typeof__(g_ubp_pad[0]) *e = &g_ubp_pad[ub_pad_cache_slot(lo, size, need)];
    if (e->buf && e->lo == lo && e->size == size && e->need == need && e->pgen == pgen &&
        e->sub == g_sub_serial && e->epoch == g_arena_epoch && e->ubs_gen == g_ubs_gen &&
        e->sbw_gen == g_sbw_gen && e->pend_gen == g_pend_gen && e->npend == g_npend &&
        e->ubd_ver == g_ubd_ver && e->ubq == g_ubq_cur_tab && e->fence == g_fence && e->nhw_sub == g_nhw_sub)
        return e;
    return NULL;
}
static __attribute__((noinline)) int ub_padded_prepare_sh_slow(__unsafe_unretained NvShader *sh, int st, int prepare) {
    int did = 0;
    uint8_t n = sh->ub_fix_n;
    uint64_t pgen = pool_gen_cur();
    for (uint8_t i = 0; i < n; i++) {
        int reg = sh->ub_fix_reg[i];
        const p_bind_buf *u = &S.ubo[st][reg];
        if (!u->addr || ((u->size - 1u) >> 8) >= sh->ub_fix_short256[i]) continue;
        uint32_t need = 4u * sh->ub_fix_words[i];
        if (ub_pad_cache_find(u->addr, u->size, need, pgen)) continue;
        void *mb = NULL; uint64_t mo = 0, gpu = 0;
        uint64_t ul = cb_len(sh, reg, u->size);
        if (!mtl_gpu_addr(u->addr, u->size, &mb, &mo, &gpu) &&
            !(ul < u->size && ul >= need && mtl_gpu_addr(u->addr, ul, &mb, &mo, &gpu))) continue;
        uint64_t live = ub_pad_live(u->addr, u->size, mb);
        if (ub_pad_prep_find(st, reg, u->addr, live, need)) continue;
        id<MTLBuffer> src = (__bridge id<MTLBuffer>)mb;
        const uint8_t *mem = src.contents ? (const uint8_t *)src.contents + mo : NULL;
        if (ub_pad_cpu_fill(u->addr, live, mem, NULL)) continue;
        if (!prepare) return 1;
        ub_pad_gpu_copy(st, reg, u->addr, live, need, src, mo, NULL);
        did = 1;
    }
    return did;
}
static inline __attribute__((always_inline)) int ub_padded_prepare_sh(__unsafe_unretained NvShader *sh, int st, int prepare) {
    if (__builtin_expect((unsigned)st >= NVN_RESOURCE_STAGES, 0)) return 0;
    if (__builtin_expect(!sh->ub_fix_init, 0)) ub_fix_init_sh(sh);
    uint8_t n = sh->ub_fix_n;
    if (!n) return 0;
    const p_bind_buf *ubos = S.ubo[st];
    for (uint8_t i = 0; i < n; i++) {
        const p_bind_buf *u = &ubos[sh->ub_fix_reg[i]];
        if (__builtin_expect(u->addr && ((u->size - 1u) >> 8) < sh->ub_fix_short256[i], 0))
            return ub_padded_prepare_sh_slow(sh, st, prepare);
    }
    return 0;
}
static uint64_t ub_padded(NvShader *sh, int st, int reg, const p_bind_buf *u, uint64_t live, uint32_t need, const uint8_t *mem, __strong id<MTLBuffer> *buf) {
    uint64_t lo = u->addr;
    const ub_pad_prep_t *prep = ub_pad_prep_find(st, reg, lo, live, need);
    if (prep) {
        *buf = prep->buf;
        ub_pad_log_once(sh, st, reg, u, live, need);
        return prep->gpu;
    }
    uint64_t pgen = pool_gen_cur();
    __typeof__(g_ubp_pad[0]) *hit = ub_pad_cache_find(lo, u->size, need, pgen);
    if (hit && hit->live == live) {
        *buf = hit->buf;
        ub_pad_log_once(sh, st, reg, u, live, need);
        return hit->gpu;
    }
    arena_at at = arena_take(need, buf);
    if (ub_pad_cpu_fill(lo, live, mem, at.cpu)) {
        memset(at.cpu + live, 0, need - (size_t)live);
        if (!g_sbw_over && !g_pend_over) {
            __typeof__(g_ubp_pad[0]) *e = &g_ubp_pad[ub_pad_cache_slot(lo, u->size, need)];
            e->lo = lo; e->size = u->size; e->live = live; e->need = need; e->pgen = pgen;
            e->sub = g_sub_serial; e->epoch = g_arena_epoch; e->ubs_gen = g_ubs_gen;
            e->sbw_gen = g_sbw_gen; e->pend_gen = g_pend_gen; e->npend = g_npend;
            e->ubd_ver = g_ubd_ver; e->ubq = g_ubq_cur_tab; e->fence = g_fence; e->nhw_sub = g_nhw_sub;
            e->gpu = at.gpu; e->buf = *buf;
        }
        ub_pad_log_once(sh, st, reg, u, live, need);
        return at.gpu;
    }
    // Safety net: every draw/dispatch/side path prepares opaque GPU-written short UBOs before opening encoders or locking g_rmu.
    RED_ONCE(209, "short uniform slot %d of shader %s (stage %d, %llu bytes < %u) had an unprepared GPU writer: falling back to current memory", reg, sh->key, st, (unsigned long long)live, need);
    if (mem && nvn_host_readable(lo, live)) memcpy(at.cpu, mem, (size_t)live);
    else memset(at.cpu, 0, (size_t)live);
    memset(at.cpu + live, 0, need - (size_t)live);
    ub_pad_log_once(sh, st, reg, u, live, need);
    return at.gpu;
}
// A CBUF slot's GPU address, and in *use the buffer it points into: the bound uniform buffer; the shadow of inline updates deferred in this pass; an arena copy padded with zeros
// when the binding is shorter than the shader reads it at fixed offsets (ub_padded); or the all-zero bank when nothing usable is bound. The full encode and the patch take it from here
static uint64_t cbuf_slot(__unsafe_unretained NvShader *sh, int nvn_stage, const nvn_rbind *b, __unsafe_unretained id<MTLBuffer> *use);
// Replay-thread per-slot pool-range and snapshot memo for uniform slots: keeps the pool pc_ent alongside the last address so new blocks in the same pool skip pc_get, and caches verified snapshot hits across draws in the same segment.
static struct { uint64_t addr, len, gen, gpu; void *mb; pc_ent pc;
                uint64_t snap_clen, snap_sub, snap_fence, snap_epoch, snap_sbw, snap_ubs, snap_gpu; const void *snap_ubq; int snap_pend; void *snap_buf; } g_cbm[NVN_RESOURCE_STAGES][16];
static __attribute__((noinline)) int cb_gpu_addr_miss(int st, int reg, uint64_t addr, uint64_t len, uint64_t gen, int memo, void **mb, uint64_t *gpu) {
    uint64_t mo;
    if (!memo) return mtl_gpu_addr(addr, len, mb, &mo, gpu);
    __typeof__(g_cbm[0][0]) *m = &g_cbm[st][reg];
    m->snap_buf = NULL;
    if (vbp_lookup(gen, addr, len, &m->pc, gpu)) {
        *mb = (__bridge void *)m->pc.buf;
        m->addr = addr; m->len = len; m->gen = gen; m->mb = *mb; m->gpu = *gpu;
        return 1;
    }
    if (!mtl_gpu_addr(addr, len, mb, &mo, gpu)) { m->addr = 0; m->pc.hi = 0; return 0; }
    m->addr = addr; m->len = len; m->gen = gen; m->mb = *mb; m->gpu = *gpu;
    const pc_ent *c = pc_get(addr, len); if (c && c->buf == (__bridge id<MTLBuffer>)*mb) { m->pc = *c; vbp_insert_addr(gen, addr, c); } else m->pc.hi = 0;
    return 1;
}
static inline __attribute__((always_inline)) int cb_gpu_addr(int st, int reg, uint64_t addr, uint64_t len, uint64_t gen, void **mb, uint64_t *gpu) {
    if (__builtin_expect((unsigned)st >= NVN_RESOURCE_STAGES || pc_tp() != g_pc_rep_tp, 0))
        return cb_gpu_addr_miss(st, reg, addr, len, gen, 0, mb, gpu);
    __typeof__(g_cbm[0][0]) *m = &g_cbm[st][reg];
    if (m->addr == addr && m->len == len && m->gen == gen) { *mb = m->mb; *gpu = m->gpu; return 1; }
    if (m->gen == gen && addr >= m->pc.lo && addr < m->pc.hi && len <= UINT64_MAX - addr && pc_holds(&m->pc, addr, len)) {
        *mb = (__bridge void *)m->pc.buf; *gpu = m->pc.gpu + (addr - m->pc.base);
        m->addr = addr; m->len = len; m->mb = *mb; m->gpu = *gpu; m->snap_buf = NULL; return 1;
    }
    return cb_gpu_addr_miss(st, reg, addr, len, gen, 1, mb, gpu);
}
// Encode-time uniform snapshot fallback (DM_NVN_UB_SNAP=1, or a range not in g_ubq_cur_tab): small CPU-written uniform ranges copied into the submission arena.
// When g_ubq_cur_tab holds a clean submit-time GPU-slab copy (mode 2), ub_snap returns its GPU address directly with no second copy or arena allocation.
enum { UBS_N = 4096, UBS_MAX = UBQ_MAX };
static struct { uint64_t addr, len, copy_len, sub, epoch, ubs_gen, gpu; __unsafe_unretained id<MTLBuffer> buf; } g_ubs[UBS_N];
static __attribute__((noinline)) uint64_t ub_snap(uint64_t addr, uint64_t len, uint64_t u_size, uint64_t direct, __unsafe_unretained id<MTLBuffer> *use) {
    uint64_t need = len < u_size ? len : ub_bound(u_size);
    if (!len || need > UBS_MAX || g_sbw_over) { g_ubs_direct++; return direct; }
    ubq_slot *qs = ubq_find_clean(addr, need);
    if (qs) {
        if (pend_hits(addr, qs->copy_len) || sbw_hits(addr, addr + qs->copy_len)) { g_ubs_direct++; return direct; }
        g_ubs_sub++; *use = (__bridge id<MTLBuffer>)qs->buf; return qs->gpu;
    }
    uint64_t copy_len = need;
    if (need > u_size) {
        uint64_t plo, phi;
        if (mtl_pool_span(addr, &plo, &phi) && addr < phi) copy_len = MIN(need, phi - addr);
        else copy_len = u_size;
    }
    if (pend_hits(addr, copy_len) || sbw_hits(addr, addr + copy_len) || gw_live(addr, addr + copy_len) || nvn_sparse_read_alias(addr, addr + copy_len) || !nvn_host_readable(addr, copy_len)) {
        g_ubs_direct++; return direct;
    }
    unsigned h = (unsigned)((addr >> 8) ^ (addr >> 21) ^ (need << 3)) & (UBS_N - 1);
    if (g_ubs[h].addr == addr && g_ubs[h].len == need && g_ubs[h].copy_len == copy_len && g_ubs[h].sub == g_sub_serial && g_ubs[h].epoch == g_arena_epoch && g_ubs[h].ubs_gen == g_ubs_gen) {
        g_ubs_reused++; *use = g_ubs[h].buf; return g_ubs[h].gpu;
    }
    __unsafe_unretained id<MTLBuffer> b; arena_at at = arena_take_u((size_t)need, &b);
    memcpy(at.cpu, (const void *)(uintptr_t)addr, (size_t)copy_len);
    if (copy_len < need) memset(at.cpu + copy_len, 0, (size_t)(need - copy_len));
    if (g_gml_on) { pthread_mutex_lock(&g_gsr_mu); uint64_t i = g_gsr_n++ % GSR_N; g_gsr[i].fence = g_fence + 1; g_gsr[i].lo = addr; g_gsr[i].hi = addr + copy_len; pthread_mutex_unlock(&g_gsr_mu); }
    g_ubs[h].addr = addr; g_ubs[h].len = need; g_ubs[h].copy_len = copy_len; g_ubs[h].sub = g_sub_serial; g_ubs[h].epoch = g_arena_epoch; g_ubs[h].ubs_gen = g_ubs_gen; g_ubs[h].gpu = at.gpu; g_ubs[h].buf = b;
    g_ubs_made++; g_ubs_bytes += copy_len; *use = b; return at.gpu;
}
static __attribute__((noinline)) uint64_t cbuf_slot_u_slow(__unsafe_unretained NvShader *sh, int nvn_stage, const nvn_rbind *b, __unsafe_unretained id<MTLBuffer> *use) {
    return cbuf_slot(sh, nvn_stage, b, use);
}
static inline __attribute__((always_inline)) uint64_t cbuf_slot_u(__unsafe_unretained NvShader *sh, int nvn_stage, const nvn_rbind *b, uint64_t pgen, __unsafe_unretained id<MTLBuffer> *use) {
    int reg = b->reg; const p_bind_buf *u = reg < 16 ? &S.ubo[nvn_stage][reg] : NULL; void *mb; uint64_t gpu;
    if (u && u->addr && u->size && __builtin_expect(ub_bound(u->size) >= 4u * b->fixw, 1) && cb_gpu_addr(nvn_stage, reg, u->addr, u->size, pgen, &mb, &gpu)
        && (!g_nubd || !ubd_hits(u->addr, u->addr + cb_len(sh, reg, u->size)))) {
        *use = (__bridge id<MTLBuffer>)mb;
        uint64_t clen = cb_len(sh, reg, u->size);
        if (__builtin_expect(mtl_ub_snap_mode() != 0, 1)) {
            uint64_t need = clen < u->size ? clen : ub_bound(u->size);
            if (__builtin_expect(!clen || need > UBS_MAX || g_sbw_over, 0)) { g_ubs_direct++; return gpu; }
            if (__builtin_expect((unsigned)nvn_stage < NVN_RESOURCE_STAGES && pc_tp() == g_pc_rep_tp && !g_pend_over, 1)) {
                __typeof__(g_cbm[0][0]) *m = &g_cbm[nvn_stage][reg];
                if (m->snap_buf && m->snap_clen == clen && m->snap_sub == g_sub_serial && m->snap_fence == g_fence &&
                    m->snap_epoch == g_arena_epoch && m->snap_ubq == g_ubq_cur_tab && m->snap_pend == g_npend &&
                    m->snap_sbw == g_sbw_gen && m->snap_ubs == g_ubs_gen) {
                    *use = (__bridge id<MTLBuffer>)m->snap_buf;
                    g_ubs_reused++;
                    return m->snap_gpu;
                }
                uint64_t sgpu = ub_snap(u->addr, clen, u->size, gpu, use);
                if (*use != (__bridge id<MTLBuffer>)mb) {
                    m->snap_clen = clen; m->snap_sub = g_sub_serial; m->snap_fence = g_fence;
                    m->snap_epoch = g_arena_epoch; m->snap_ubq = g_ubq_cur_tab; m->snap_pend = g_npend;
                    m->snap_sbw = g_sbw_gen; m->snap_ubs = g_ubs_gen; m->snap_gpu = sgpu; m->snap_buf = (__bridge void *)*use;
                }
                return sgpu;
            }
            return ub_snap(u->addr, clen, u->size, gpu, use);
        }
        return gpu;
    }
    return cbuf_slot_u_slow(sh, nvn_stage, b, use);
}
static uint64_t cbuf_slot(__unsafe_unretained NvShader *sh, int nvn_stage, const nvn_rbind *b, __unsafe_unretained id<MTLBuffer> *use) {   // *use is not retained (a pool's buffer, the zero bank or an arena block, each held by its table): a retain and a release a uniform slot otherwise
    int reg = b->reg; const p_bind_buf *u = reg < 16 ? &S.ubo[nvn_stage][reg] : NULL;
    void *mb; uint64_t mo, gpu;
    uint64_t ul = u ? cb_len(sh, reg, u->size) : 0;
    // A bind can advertise a full constant bank over a smaller allocation. The proven
    // read extent must fit the pool before the shader can use that allocation directly.
    if (!u || !u->addr || !u->size || (!mtl_gpu_addr(u->addr, u->size, &mb, &mo, &gpu)
        && !(ul < u->size && ul >= 4u * b->fixw && mtl_gpu_addr(u->addr, ul, &mb, &mo, &gpu)))) {
        // A slot the game bound empty itself (size 0): every read is past the binding's size, which reads 0 on Maxwell as for a short binding (ub_padded), so the zero bank
        // is what it reads. Resident Evil 4 binds compute slot 1 so before every dispatch of 4e06df4bbdf9b7c9, whose cb1 reads it does not use. Noted once; a slot never bound and
        // an address in no pool stay red
        if (u && !u->size && (S.ubo_set[nvn_stage] >> reg & 1)) {
            static int noted; if (!noted++) MLOG("stage %d cb%d is bound empty by the game (address %#llx, size 0): shader %s reads it as 0, as a read past a binding's size is (frame %llu)", nvn_stage, reg, (unsigned long long)u->addr, sh->key, (unsigned long long)atomic_load(&g_cur_frame));
            *use = zero_bank(); return zero_bank_gpu(); }
        if (cb_miss_first(sh->key, nvn_stage, reg, u && u->addr)) { char note[400] = ""; if (u && u->addr) dm_gfx_addr_note(u->addr, note, sizeof note);   // which shader, and what the address is (unbound, or in no pool)
            MLOG("[RED] stage %d cb%d has no uniform buffer bound: shader %s, address %#llx size %#llx (frame %llu)%s", nvn_stage, reg, sh->key, u ? (unsigned long long)u->addr : 0ull, u ? (unsigned long long)u->size : 0ull,
                 (unsigned long long)atomic_load(&g_cur_frame), note); }
        *use = zero_bank(); return zero_bank_gpu(); }
    if (__builtin_expect(ub_bound(u->size) < 4u * b->fixw, 0)) {   // bound shorter than the shader reads it at fixed offsets: those reads give 0, as on Maxwell
        uint64_t live = ub_pad_live(u->addr, u->size, mb);   // the pool may end before the rounded size
        id<MTLBuffer> src = (__bridge id<MTLBuffer>)mb;
        const uint8_t *mem = src.contents ? (const uint8_t *)src.contents + mo : NULL;
        id<MTLBuffer> pb; uint64_t pg = ub_padded(sh, nvn_stage, reg, u, live, 4u * b->fixw, mem, &pb); *use = pb; return pg; }
    *use = (__bridge id<MTLBuffer>)mb;
    if (g_nubd && ubd_hits(u->addr, u->addr + ul)) {   // inline updates deferred in this pass (see mtl_sub_update); ubd_conflict made sure they cover the binding or the rest can be read from memory
        uint64_t g; const uint8_t *c; if (ubd_covers(u->addr, u->addr + ul)) gpu = ubd_shadow(u->addr, u->addr + ul);
        else if (ubp_get(u->addr, u->addr + ul, &g, &c)) gpu = g;
        else RED_ONCE(92, "a uniform update deferred inside the pass covers only part of the binding (stage %d cb%d): the content before the update is read", nvn_stage, reg);
        return gpu; }
    if (__builtin_expect(mtl_ub_snap_mode() != 0, 1)) return ub_snap(u->addr, ul, u->size, gpu, use);
    return gpu;
}
// The uniform slots' bound sizes (DMSH_CBSIZE_BANK), which the translator's reads at computed offsets compare with: one past its slot's size, rounded up to 256 bytes (ub_bound), gives 0, as on Maxwell. 0 for an unbound slot,
// whose reads go to the zero bank (cbuf_slot) and get 0 here too. Kept per stage while in the current arena (g_arena_epoch) and reused when g_cbsize_gen or the rounded sizes match.
enum { CBSIZE_WORDS = 4 * ((DMSH_CBSIZE_SLOTS + 3) / 4) };
static struct { uint32_t d[CBSIZE_WORDS]; uint64_t gpu, epoch, sgen; __unsafe_unretained id<MTLBuffer> buf; } g_cbsc[NVN_RESOURCE_STAGES];
static __attribute__((noinline)) uint64_t cbsize_table_slow(int nvn_stage, __unsafe_unretained id<MTLBuffer> *use) {
    uint32_t d[CBSIZE_WORDS]; memset(d, 0, sizeof d);
    int valid = (unsigned)nvn_stage < NVN_RESOURCE_STAGES;
    if (valid) for (int r = 0; r < DMSH_CBSIZE_SLOTS; r++) { const p_bind_buf *u = &S.ubo[nvn_stage][r]; if (u->addr) d[r] = u->size < 65536 ? (uint32_t)ub_bound(u->size) : 65536; }   // rounded up to 256, as the driver gives it to the GPU (ub_bound)
    if (valid && g_cbsc[nvn_stage].epoch == g_arena_epoch && g_cbsc[nvn_stage].gpu && !memcmp(g_cbsc[nvn_stage].d, d, sizeof d)) {
        g_cbsc[nvn_stage].sgen = g_cbsize_gen[nvn_stage]; *use = g_cbsc[nvn_stage].buf; return g_cbsc[nvn_stage].gpu;
    }
    arena_at at = arena_take_u(sizeof d, use); memcpy(at.cpu, d, sizeof d);
    if (valid) { memcpy(g_cbsc[nvn_stage].d, d, sizeof d); g_cbsc[nvn_stage].gpu = at.gpu; g_cbsc[nvn_stage].buf = *use; g_cbsc[nvn_stage].epoch = g_arena_epoch; g_cbsc[nvn_stage].sgen = g_cbsize_gen[nvn_stage]; }
    return at.gpu;
}
static inline __attribute__((always_inline)) uint64_t cbsize_table_u(int nvn_stage, __unsafe_unretained id<MTLBuffer> *use) {
    if (__builtin_expect((unsigned)nvn_stage < NVN_RESOURCE_STAGES && g_cbsc[nvn_stage].epoch == g_arena_epoch && g_cbsc[nvn_stage].sgen == g_cbsize_gen[nvn_stage] && g_cbsc[nvn_stage].gpu, 1)) {
        *use = g_cbsc[nvn_stage].buf; return g_cbsc[nvn_stage].gpu;
    }
    return cbsize_table_slow(nvn_stage, use);
}
static uint64_t cbsize_table(int nvn_stage, __strong id<MTLBuffer> *use) { __unsafe_unretained id<MTLBuffer> b; uint64_t r = cbsize_table_u(nvn_stage, &b); *use = b; return r; }
// A storage buffer by address (SBUFU / SBUFQ) has no size: on the console the shader reads the GPU's page table as far as it indexes from the address, the pages mapped there and 0 for an
// unmapped one. The host binds the Metal buffer that holds the address, a memory pool, a large pool's chunk or a sparse pool's mapped run, and a read past its end reached whatever lay
// after it in the GPU's address space: PRAGMATA's GI voxeliser ef4ad01151918469 reads 0x150000 bytes and more from the base of a 1 GB sparse pool with one 0xc0000-byte run mapped
// there, and the other memory's bytes became hot surfel colours that the GI spread through the R53 hangar (GitHub issue #2618). So the translator compares each access with the memory
// bound (Ryujinx TranslationFlags.MetalStorageBounds), from the shader's length table (dmsh_abi.h DMSH_SBLEN_BANK): the binding's words before the address, then those plus the
// words from it to the buffer's end. Out of it a load gives 0 and a store or an atomic is dropped, as on an unmapped page. buf nil: a dummy, nothing readable
static inline void sblen_put_len(uint32_t *t, const nvn_rbind *b, uint64_t len, uint64_t off) {
    if (!t || !b->sbx) return;
    uint64_t before = off <= len ? off >> 2 : 0, total = off <= len ? before + ((len - off) >> 2) : 0;
    if (total > UINT32_MAX) { total = UINT32_MAX; if (before > total) before = total; }   // a binding is far smaller than 16 GB; kept inside the u32 the comparison wraps at
    t[2 * (b->sbx - 1)] = (uint32_t)before; t[2 * (b->sbx - 1) + 1] = (uint32_t)total;
}
// An eligible bounded storage binding (rf.sblen_fits) that is not an aligned SBUFP / UBOP of known size inside room: sh's pipelines keep the length-table tests for that slot from now on.
static void sb_note(__unsafe_unretained NvShader *sh, const nvn_rbind *b, const p_bind_buf *u, uint64_t room) {
    if (!b->sbx) return;
    uint32_t bit = 1u << (b->sbx <= 32 ? b->sbx - 1 : 31);
    uint32_t cur = atomic_load_explicit(&sh->sb_live, memory_order_relaxed);
    if (__builtin_expect((cur & bit) || !sh->rf.sblen_fits, 0)) return;
    uint64_t need = u && u->size <= UINT64_MAX - 3 ? ((u->size + 3) & ~3ull) : UINT64_MAX;
    if ((b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_UBOP) && u && u->addr && !(u->addr & 3) && u->size && need <= room) return;
    atomic_fetch_or_explicit(&sh->sb_live, bit, memory_order_release); g_sb_flip = 1;
    static int n; if (n++ < 16) MLOG("shader %s: bounded storage binding kind %d reg %d sbx %u (addr %#llx, size %llu, Metal buffer room %llu) keeps its length-table tests", sh->key, b->kind, b->reg, b->sbx,
                                    u ? (unsigned long long)u->addr : 0ull, u ? (unsigned long long)u->size : 0ull, (unsigned long long)room);
}
static void sb_note_addr(__unsafe_unretained NvShader *sh, const nvn_rbind *b, uint64_t addr, int hit, int whole_ord) {
    if (!b->sbx) return;
    uint32_t bit = 1u << (b->sbx <= 32 ? b->sbx - 1 : 31);
    uint32_t cur = atomic_load_explicit(&sh->sb_live, memory_order_relaxed);
    if (__builtin_expect((cur & bit) || !sh->rf.sblen_fits, 0)) return;
    if (hit && addr && !(addr & 3) && whole_ord) return;
    atomic_fetch_or_explicit(&sh->sb_live, bit, memory_order_release); g_sb_flip = 1;
    static int n; if (n++ < 16) MLOG("shader %s: bounded storage binding kind %d reg %d sbx %u (addr %#llx, hit %d, whole_ord %d) keeps its length-table tests", sh->key, b->kind, b->reg, b->sbx, (unsigned long long)addr, hit, whole_ord);
}
static void sblen_put(uint32_t *t, const nvn_rbind *b, __unsafe_unretained id<MTLBuffer> buf, uint64_t off) {
    sblen_put_len(t, b, buf ? buf.length : 0, off);
}
const uint8_t **nvn_sparse_buffer_pages(uint64_t a, uint64_t *n, uint64_t direct_end);
uint64_t nvn_vpool_mapped_span(uint64_t a);
int nvn_vpool_mapped_bounds(uint64_t a, uint64_t *lo_out, uint64_t *hi_out, uint64_t *map_gen_out, int *has_shadow_out);
// A dispatch's hoisted first-invocation store follows the same mapping as its shader.
static void storage_initial_store(const p_bind_buf *u, uint64_t word, uint32_t value) {
    if (!u->addr) return;
    uint64_t offset = word * 4, dst = u->addr + offset, dof;
    void *db;
    if (!mtl_addr(dst, 4, &db, &dof)) {
        if (offset + 4 > u->size || (dst & 3)) return;
        uint64_t size = 4;
        const uint8_t **pages = nvn_sparse_buffer_pages(dst, &size, 0);
        if (!pages) return;
        uint64_t at = (uintptr_t)pages[0] + (dst & 0xfff);
        free(pages);
        if (size < 4 || !mtl_addr(at, 4, &db, &dof)) return;
    }
    sub_fill_buffer(dst, 4, value, db, dof);
}
enum { SBUF_MAPS = 64 };
static uint64_t g_sbuf_epoch = 1;
static struct {
    uint64_t addr, size, direct_end, pool_gen, sparse_gen;
    uint32_t end;
    __strong id<MTLBuffer> pages;
} g_sbuf_maps[SBUF_MAPS];

// A map owns only its address table. The registered pools own the buffers named by the table and retire
// them at the submission fence when a mapping changes, just as for an ordinary storage binding.
static uint64_t sbuf_sparse(uint32_t *t, const nvn_rbind *b, uint64_t addr, uint64_t size, uint64_t direct_end) {
    if (!t || !b->sbx) return 0;
    uint32_t *words = t + 2 * DMSH_SBLEN_SLOTS + 4 * (b->sbx - 1);
    if ((b->kind != NVN_RB_SBUFP && b->kind != NVN_RB_UBOP) || !addr || size <= direct_end || (addr & 3) || size / 4 > INT32_MAX) return 0;
    uint64_t vg = nvn_sparse_gen();
    if (!vg) return 0;
    uint64_t pg = pool_gen_cur();
    unsigned k = (unsigned)(((addr >> 12) * 0x9E3779B97F4A7C15ull) >> (64 - 6));
    typeof(g_sbuf_maps[0]) *entry = &g_sbuf_maps[k];
    if (entry->addr != addr || entry->size != size || entry->direct_end != direct_end || entry->pool_gen != pg || entry->sparse_gen != vg) {
        uint64_t span = size;
        const uint8_t **source = nvn_sparse_buffer_pages(addr, &span, direct_end);
        id<MTLBuffer> table = nil;
        if (source) {
            uint64_t count = sp_pages_n(addr, span);
            table = [g_dev newBufferWithLength:count * sizeof(uint64_t) options:MTLResourceStorageModeShared];
            if (!table) MDIE("sparse storage page table of %llu pages", (unsigned long long)count);
            uint64_t *page = table.contents;
            for (uint64_t i = 0; i < count;) {
                if (!source[i]) { page[i++] = 0; continue; }
                uint64_t end = i + 1;
                while (end < count && (uintptr_t)source[end] == (uintptr_t)source[end - 1] + 0x1000) end++;
                // Resolve per backing buffer (one 4 KiB page at a time, stepping to the buffer's end) so a
                // page table never forces a cross-segment REACH_SPAN allocation or advances g_pool_gen.
                while (i < end) {
                    void *buf; uint64_t off, gpu, blen = 0;
                    if (!mtl_gpu_addr_len((uintptr_t)source[i], 0x1000, &buf, &off, &gpu, &blen)) { page[i++] = 0; continue; }
                    uint64_t avail = blen > off ? (blen - off) >> 12 : 1;
                    uint64_t step = avail ? MIN(end - i, avail) : 1;
                    for (uint64_t j = 0; j < step; j++) page[i + j] = gpu + (j << 12);
                    i += step;
                }
            }
            free(source);
            res_add(table);
            res_commit();
        }
        if (entry->pages) { defer_obj_release(entry->pages); g_sbuf_epoch++; }
        entry->addr = addr;
        entry->size = size;
        entry->direct_end = direct_end;
        entry->pool_gen = pg;
        entry->sparse_gen = vg;
        entry->end = table ? (uint32_t)(span >> 2) : 0;
        entry->pages = table;
    }
    if (!entry->pages) return 0;
    uint64_t gpu = entry->pages.gpuAddress;
    words[0] = (uint32_t)gpu;
    words[1] = (uint32_t)(gpu >> 32);
    words[2] = (uint32_t)((addr & 0xFFF) >> 2);
    words[3] = entry->end;
    return (uint64_t)entry->end << 2;
}
// Whether a block of sh can be patched when only what the uniform bindings point at changed: every binding that reads through a uniform buffer is a plain CBUF slot, CBSIZE, or a
// read-only bindless handle/address read (TEXU, SAMPU, TBUFU, RO SBUFU, RO non-atomic IMGU) whose UBO slot(s) are tracked in ab_hu_mask; encode_args_patch_cb patches plain CBUF/CBSIZE/GMEM
// slots only when every slot in ab_hu_mask and the UBO/pool clean epochs are unchanged, falling back to encode_args_slow otherwise. An allow-list, so a new kind is never patched
static int args_cbuf_only(__unsafe_unretained NvShader *sh) {
    if (__builtin_expect(g_res_check_on, 0)) return 0;   // the resource check (USE) sees every slot of a full encode
    if (sh->ab_cbuf_only) return sh->ab_cbuf_only == 1;
    int ok = 1, gmem_n = 0, sbufu_rw_n = 0; uint16_t hu_mask = 0;
    for (int i = 0; i < sh->rf.nb && ok; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_CBUF: break;
            case NVN_RB_GMEM: if (gmem_n++ || b->aid >= 255) ok = 0; break;   // read-only raw pool table (GMEML stays rejected): encode_args_patch_cb refreshes + notes it
            case NVN_RB_SAMP: case NVN_RB_SAMPT: case NVN_RB_SAMPI: case NVN_RB_TEX: case NVN_RB_IMG: case NVN_RB_SBUFP: case NVN_RB_TEXP: case NVN_RB_SAMPP: case NVN_RB_IMGP: case NVN_RB_TEXQUERY: case NVN_RB_TEXMETA: case NVN_RB_SUPPORT: case NVN_RB_C1:
            case NVN_RB_DRV0: case NVN_RB_DRV2: case NVN_RB_PUSH: case NVN_RB_BORDER: case NVN_RB_GEOMETRY: case NVN_RB_CBSIZE: case NVN_RB_TBIAS: case NVN_RB_SBLEN: break;   // TBIAS/SBLEN: SBUFU is guarded by ab_hu_mask + ab_hu_pgen; SBUFQ/UBOP stay rejected; TEXP/SAMPP/IMGP/TEXQUERY follow pool bases (args_dirty_all) and g_psnap_gen (checked before this)
            case NVN_RB_TEXU: case NVN_RB_SAMPU: case NVN_RB_TBUFU:
                if (b->kind == NVN_RB_SAMPU && b->soff && b->sreg == DMSH_SREG_C2) {
                    if (!b->raw_id && (unsigned)b->reg < 16) hu_mask |= (uint16_t)(1u << b->reg);   // samp_tex_id / rect / aniso still reads b->reg when !raw_id
                    break;
                }
                if ((unsigned)b->reg < 16) hu_mask |= (uint16_t)(1u << b->reg); else ok = 0;
                if (ok && b->soff) { if ((unsigned)b->sreg < 16) hu_mask |= (uint16_t)(1u << b->sreg); else ok = 0; }
                break;
            case NVN_RB_SBUFU:
                if ((unsigned)b->reg >= 16 || (b->rw && sbufu_rw_n++ >= 8)) ok = 0; else hu_mask |= (uint16_t)(1u << b->reg);
                break;
            case NVN_RB_SBUFQ:
                if (b->rw && sbufu_rw_n++ >= 8) ok = 0;
                break;
            case NVN_RB_IMGU:
                if (b->rw || b->atom || (unsigned)b->reg >= 16) ok = 0; else hu_mask |= (uint16_t)(1u << b->reg);
                break;
            default: ok = 0; break;
        }
    }
    sh->ab_hu_mask = ok ? hu_mask : 0;
    sh->ab_cbuf_only = ok ? 1 : 2;
    return sh->ab_cbuf_only == 1;
}
// The shader lists of the last CBS_FLY committed command buffers, by fence: a hang report names what the command buffer it waits for runs (mtl_wait_at)
#define CBS_FLY 64
static struct { uint64_t fence; cbs_list *l; } g_cbs_fly[CBS_FLY]; static uint32_t g_cbs_fly_i;
static void cbs_fly_put(uint64_t fence, const cbs_list *l) {
    if (!l) return;
    cbs_list *c = malloc(sizeof *c + l->n * sizeof *l->e); if (!c) return;
    memcpy(c, l, sizeof *c + l->n * sizeof *l->e);
    pthread_mutex_lock(&g_cbs_mu); uint32_t i = g_cbs_fly_i++ % CBS_FLY; free(g_cbs_fly[i].l); g_cbs_fly[i].fence = fence; g_cbs_fly[i].l = c; pthread_mutex_unlock(&g_cbs_mu);
}
// The last IND_FLY indirect dispatches (fence of their command buffer, shader, where the GPU reads the group counts): a hang report prints the counts as they are now
#define IND_FLY 64
static struct { uint64_t fence, ind, off; void *buf; char key[CBS_KEY]; } g_ind_fly[IND_FLY]; static uint32_t g_ind_fly_i;
static void ind_fly_put(const char *key, uint64_t ind, uint64_t off, void *buf) {
    pthread_mutex_lock(&g_cbs_mu); uint32_t i = g_ind_fly_i++ % IND_FLY;
    g_ind_fly[i].fence = g_fence + 1; g_ind_fly[i].ind = ind; g_ind_fly[i].off = off; g_ind_fly[i].buf = buf; strlcpy(g_ind_fly[i].key, key, CBS_KEY);
    pthread_mutex_unlock(&g_cbs_mu);
}
static void cbs_fly_report_locked(uint64_t fence) {
    for (uint32_t i = 0; i < CBS_FLY; i++) if (g_cbs_fly[i].l && g_cbs_fly[i].fence == fence) {
        const cbs_list *l = g_cbs_fly[i].l; char b[CBS_SHOW * (CBS_KEY + 1) + 32], *e = b; *b = 0;
        for (uint32_t k = 0; k < l->n && k < CBS_SHOW; k++) e += snprintf(e, sizeof b - (size_t)(e - b), "%s%s", k ? " " : "", l->e[k].key);
        MLOG("[RED] game shaders of the command buffer of fence %llu: %u: %s%s", (unsigned long long)fence, l->n, l->n ? b : "none", l->n > CBS_SHOW ? " and more" : "");
    }
    for (uint32_t i = 0; i < IND_FLY; i++) if (g_ind_fly[i].buf && g_ind_fly[i].fence == fence) {
        const uint32_t *g = (const uint32_t *)((uint8_t *)[(__bridge id<MTLBuffer>)g_ind_fly[i].buf contents] + g_ind_fly[i].off);
        MLOG("[RED]   its indirect dispatch of %s: %u x %u x %u groups now at %#llx", g_ind_fly[i].key, g[0], g[1], g[2], (unsigned long long)g_ind_fly[i].ind);
    }
}
static void cbs_fly_report(uint64_t fence) {
    pthread_mutex_lock(&g_cbs_mu);
    cbs_fly_report_locked(fence);
    pthread_mutex_unlock(&g_cbs_mu);
}
static void cbs_fly_report_trylock(uint64_t fence) {
    if (pthread_mutex_trylock(&g_cbs_mu)) return;
    cbs_fly_report_locked(fence);
    pthread_mutex_unlock(&g_cbs_mu);
}
typedef struct {
    uint64_t scene, parameters, errors, instance_sbt, bank0, bank3, vft;
    uint8_t image_class[DMSH_RT_IMAGE_SLOTS]; // float0, signed1, unsigned2, unbound/unsupported3.
} rt_argument_values;
static int g_as_dirty;
static void as_barrier(void);

static int encode_args_full(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, const rt_argument_values *rt);
static int encode_args_(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex) {
    return encode_args_full(en, sh, nvn_stage, metal_vertex, NULL);
}
#define ZA_K(k) (1ull << NVN_RB_##k)
static const uint64_t ZA_ADDR_KINDS = ZA_K(CBUF) | ZA_K(SBUFP) | ZA_K(SUPPORT) | ZA_K(C1) | ZA_K(DRV0) | ZA_K(DRV2) | ZA_K(UBOP) | ZA_K(SBUFU) | ZA_K(GEOMETRY) | ZA_K(TEXP) | ZA_K(SAMPP) | ZA_K(IMGP) | ZA_K(TEXH) |
                                      ZA_K(SAMPH) | ZA_K(BORDER) | ZA_K(PUSH) | ZA_K(GMEM) | ZA_K(GMEML) | ZA_K(CBSIZE) | ZA_K(SBUFQ) | ZA_K(TBIAS) | ZA_K(SBLEN) |
                                      ZA_K(RT_PARAMETERS) | ZA_K(RT_ERRORS) | ZA_K(RT_INSTANCE_SBT) | ZA_K(RT_BANK0) | ZA_K(RT_BANK3) | ZA_K(TEXQUERY) | ZA_K(TEXMETA);   // binding kinds whose slot holds a GPU address
#undef ZA_K
static void args_check_addresses(const nvn_refl *rf, const uint64_t *slots, size_t arg_len, int nvn_stage) {
    for (int i = 0; i < rf->nb; i++) { const nvn_rbind *b = &rf->b[i];
        // The composed mesh uses the lean kernel's layout, but dmsh_mesh.compose replaces capture, output and topology accesses
        // with threadgroup values, a local mask and identity indices. Only geometry reg 3 (vb_info) is still read through this block.
        // Keep checking every helper in the compute path and every guest binding in both paths.
        if (g_args_mesh && nvn_stage == 2 && b->kind == NVN_RB_GEOMETRY && (b->reg < 3 || b->reg == 4)) continue;
        if ((ZA_ADDR_KINDS >> b->kind & 1) && (size_t)b->aid * 8 < arg_len && slots[b->aid] < ZA_LOW) {
            if (za_wants_text(0)) { char w[64]; snprintf(w, sizeof w, "stage %d argument block (binding kind %d) slot", nvn_stage, b->kind); za_note(w, b->aid, slots[b->aid]); }
            else za_count(0);
        }
    }
}
// Allow-list for incremental TEXP/SAMPP pool-table slot refresh when g_psnap_gen advanced (no htab, no IMGP/TEXQUERY, no f1d row header).
static __attribute__((noinline)) int args_pool_patchable_build(__unsafe_unretained NvShader *sh) {
    if (sh->rf.htab) { sh->ab_pool_ok = 2; return 0; }
    int n = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        if (b->kind == NVN_RB_TEXP || b->kind == NVN_RB_SAMPP) {
            if (b->f1d || n >= (int)sizeof sh->ab_pool_ix) { sh->ab_pool_ok = 2; return 0; }
            sh->ab_pool_ix[n++] = (uint8_t)i;
        } else if (b->kind == NVN_RB_IMGP || b->kind == NVN_RB_TEXQUERY || b->kind == NVN_RB_TEXH || b->kind == NVN_RB_SAMPH) {
            sh->ab_pool_ok = 2; return 0;
        }
    }
    sh->ab_pool_n = (uint8_t)n;
    sh->ab_pool_ok = 1;
    return 1;
}
static inline __attribute__((always_inline)) int args_pool_patchable(__unsafe_unretained NvShader *sh) {
    if (__builtin_expect(g_res_check_on, 0)) return 0;
    if (__builtin_expect(sh->ab_pool_ok != 0, 1)) return sh->ab_pool_ok == 1;
    return args_pool_patchable_build(sh);
}
static uint64_t g_hu_snap_id;
static inline int hu_bind_word(const nvn_rbind *b, const uint8_t *const base[16], const uint64_t sz[16], uint64_t *out) {
    int r = b->reg;
    if ((unsigned)r >= 16 || !base[r] || b->off < 0) return 0;
    if (b->kind == NVN_RB_SBUFU) {
        if ((uint64_t)b->off + 8u > sz[r]) return 0;
        uint64_t a = 0; memcpy(&a, base[r] + b->off, 8);
        *out = a; return 1;
    }
    if ((uint64_t)b->off + 4u > sz[r]) return 0;
    uint32_t w0 = 0, w1 = 0; memcpy(&w0, base[r] + b->off, 4);
    if (b->soff) {
        int sr = b->sreg, so = b->soff - 1;
        if ((unsigned)sr >= 16 || !base[sr] || so < 0 || (uint64_t)so + 4u > sz[sr]) return 0;
        memcpy(&w1, base[sr] + so, 4);
    }
    *out = (uint64_t)w0 | ((uint64_t)w1 << 32);
    return 1;
}
static __attribute__((noinline)) void ab_hu_snap_build(__unsafe_unretained NvShader *sh) {
    uint8_t bix[SH_HU_MAX]; int n = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_TEXU: case NVN_RB_SAMPU: case NVN_RB_TBUFU: case NVN_RB_SBUFU: case NVN_RB_IMGU:
                if (b->n || (unsigned)b->reg >= 16 || (b->soff && (unsigned)b->sreg >= 16) || n >= SH_HU_MAX) { sh->ab_hu_ok = 2; return; }
                bix[n++] = (uint8_t)i;
                break;
            default: break;
        }
    }
    if (!n) { sh->ab_hu_ok = 2; return; }
    sh_hu_snap *sp = calloc(1, sizeof *sp + (size_t)n * sizeof(uint64_t) + (size_t)n * sizeof(uint8_t));
    if (!sp) { sh->ab_hu_ok = 2; return; }
    sp->n = (uint8_t)n;
    sp->bix = (uint8_t *)(sp->val + n);
    memcpy(sp->bix, bix, (size_t)n);
    sh->ab_hu_snap = sp;
    sh->ab_hu_ok = 1;
}
// Content check for bindless-in-UBO shaders (TEXU/SAMPU/TBUFU/SBUFU/IMGU): when a handle-bearing UBO moves to a new ring-buffer address
// without changing the actual handle/address words, preserve argument-block patching and draw_samples_rt / fb_prepare memoization.
static __attribute__((noinline)) int sh_hu_snap_match_slow(__unsafe_unretained NvShader *sh, int nvn_stage) {
    sh_hu_snap *sp = sh->ab_hu_snap;
    if (!sp || !sp->valid || sp->stage != (uint8_t)nvn_stage || g_sbw_over || g_pend_over || !sh->ab_hu_mask) return 0;
    uint64_t ugen = g_args_ugen[nvn_stage], dgen = g_hu_gen, rcg = g_ubo_rc_gen, ubdv = g_ubd_ver, pgen = pool_gen_cur(), sgen = nvn_sparse_gen_fast();
    int np = g_npend;
    const uint8_t *base[16]; uint64_t sz[16];
    int ok = 1;
    for (unsigned m = sh->ab_hu_mask; m; m &= m - 1) {
        int r = __builtin_ctz(m);
        base[r] = ubo_rc_base(nvn_stage, r, &sz[r]);
        if (!base[r]) { ok = 0; break; }
    }
    if (ok) {
        const nvn_rbind *rb = sh->rf.b;
        for (int k = 0; k < sp->n; k++) {
            uint64_t w = 0;
            if (!hu_bind_word(&rb[sp->bix[k]], base, sz, &w) || w != sp->val[k]) { ok = 0; break; }
        }
    }
    if (ok || pc_tp() == g_pc_rep_tp) {
        sp->match_ugen = ugen; sp->match_dgen = dgen; sp->match_rcg = rcg; sp->match_ubdv = ubdv;
        sp->match_pgen = pgen; sp->match_sgen = sgen; sp->match_np = np; sp->match_res = (uint8_t)ok;
    }
    return ok;
}
static inline int sh_hu_snap_match(__unsafe_unretained NvShader *sh, int nvn_stage) {
    sh_hu_snap *sp = sh->ab_hu_snap;
    if (!sp || !sp->valid || sp->stage != (uint8_t)nvn_stage || g_sbw_over || g_pend_over) return 0;
    if (__builtin_expect(sp->match_ugen == g_args_ugen[nvn_stage] && sp->match_dgen == g_hu_gen &&
                         sp->match_rcg == g_ubo_rc_gen && sp->match_ubdv == g_ubd_ver &&
                         sp->match_pgen == pool_gen_cur() && sp->match_sgen == nvn_sparse_gen_fast() &&
                         sp->match_np == g_npend, 1)) return sp->match_res;
    return sh_hu_snap_match_slow(sh, nvn_stage);
}
static inline int args_hu_clean(__unsafe_unretained NvShader *sh, int nvn_stage, uint64_t kept_ugen) {
    if (__builtin_expect(sh->ab_hu_mask == 0, 1)) return 1;
    if (g_sbw_over || g_pend_over || sh->ab_hu_dgen != g_hu_gen || sh->ab_hu_pgen != pool_gen_cur()) return 0;
    int dirty = 0;
    for (unsigned m = sh->ab_hu_mask; m; m &= m - 1)
        if (g_ubo_sgen[nvn_stage][__builtin_ctz(m)] > kept_ugen) { dirty = 1; break; }
    if (!dirty) return 1;
    sh_hu_snap *sp = sh->ab_hu_snap;
    if (sp && sp->valid && sp->tb2_gen == atomic_load_explicit(&g_tb2_retire_gen, memory_order_relaxed) && sh_hu_snap_match(sh, nvn_stage)) return 1;
    return 0;
}
static __attribute__((noinline)) void ab_ix_build(__unsafe_unretained NvShader *sh) {
    int n = 0; uint16_t cb_mask = 0; uint8_t has_cbs = 0, cb_other = 0;
    int direct = 1, cbs_n = 0, drv0_n = 0, drv2_n = 0, sblen_n = 0;
    memset(sh->ab_cb_bix, 0xff, sizeof sh->ab_cb_bix); sh->ab_cbs_aid = 0xff; sh->ab_gmem_aid = 0xff; sh->ab_drv0_aid = 0xff; sh->ab_drv2_aid = 0xff; sh->ab_sblen_aid = 0xff;
    for (int i = 0; i < sh->rf.nb; i++) {
        int k = sh->rf.b[i].kind;
        if (k == NVN_RB_GMEM && sh->rf.b[i].aid < 255) { sh->ab_gmem_aid = (uint8_t)sh->rf.b[i].aid; continue; }
        if (k == NVN_RB_SBLEN) {
            if (!sblen_n++ && sh->rf.b[i].aid < 255) sh->ab_sblen_aid = (uint8_t)sh->rf.b[i].aid;
            else sh->ab_sblen_aid = 0xff;
            continue;
        }
        if (k == NVN_RB_DRV0) {
            if (!drv0_n++ && !sh->mesh_kind && sh->rf.b[i].aid < 255) sh->ab_drv0_aid = (uint8_t)sh->rf.b[i].aid;
            else sh->ab_drv0_aid = 0xff;
            continue;
        }
        if (k == NVN_RB_DRV2) {
            if (!drv2_n++ && sh->rf.b[i].aid < 255) sh->ab_drv2_aid = (uint8_t)sh->rf.b[i].aid;
            else sh->ab_drv2_aid = 0xff;
            continue;
        }
        if (n <= (int)sizeof sh->ab_ix && (k == NVN_RB_CBUF || k == NVN_RB_CBSIZE)) {
            if (n < (int)sizeof sh->ab_ix) sh->ab_ix[n] = (uint8_t)i;
            n++;
            if (k == NVN_RB_CBUF) {
                int reg = sh->rf.b[i].reg;
                if (reg < 16) {
                    cb_mask |= (uint16_t)(1u << reg);
                    if (sh->ab_cb_bix[reg] == 0xff) sh->ab_cb_bix[reg] = (uint8_t)i;
                    else direct = 0;
                } else { cb_other = 1; direct = 0; }
            } else {
                has_cbs = 1;
                if (cbs_n == 0 && sh->rf.b[i].aid < 255) sh->ab_cbs_aid = (uint8_t)sh->rf.b[i].aid;
                else direct = 0;
                cbs_n++;
            }
        }
    }
    if (n > (int)sizeof sh->ab_ix) direct = 0;
    sh->ab_cb_mask = cb_mask; sh->ab_has_cbsize = has_cbs; sh->ab_cb_other = cb_other; sh->ab_cb_direct = (uint8_t)direct;
    sh->ab_np = n > (int)sizeof sh->ab_ix ? 0xff : (uint8_t)(n + 1);
}
static __attribute__((noinline)) void ab_gix_build(__unsafe_unretained NvShader *sh) {
    int n = 0, sblen_aid = 255, sblen_bad = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        int k = sh->rf.b[i].kind;
        if (k == NVN_RB_SBLEN) { if (sh->rf.b[i].aid < 255) sblen_aid = sh->rf.b[i].aid; else sblen_bad = 1; }
        if (sh->rf.b[i].sbx && k != NVN_RB_SBUFP) sblen_bad = 1;
        if (k == NVN_RB_CBUF || k == NVN_RB_CBSIZE || k == NVN_RB_GEOMETRY || k == NVN_RB_SBUFP || k == NVN_RB_UBOP) { if (n < (int)sizeof sh->ab_gix) sh->ab_gix[n] = (uint8_t)i; n++; }
    }
    sh->ab_gnp = n > (int)sizeof sh->ab_gix ? 0xff : (uint8_t)(n + 1);
    sh->ab_sblen_aid = (uint8_t)sblen_aid;
    sh->ab_sblen_ok = (sh->rf.sblen && !sblen_bad && sblen_aid < 255) ? 1 : 0;
}
static __attribute__((noinline)) int encode_args_slow(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, const rt_argument_values *rt, NSUInteger arg_len, int render_binding);
static inline void encode_args_patch_cb_slots(uint64_t *p, __unsafe_unretained NvShader *sh, int nvn_stage, uint64_t kept_ugen, unsigned dirty_cb, int cbs_dirty, int ix_ok) {
    if (dirty_cb || cbs_dirty) {
        uint64_t pgen = pool_gen_cur();
        if (__builtin_expect(ix_ok && sh->ab_cb_direct, 1)) {
            for (unsigned m = dirty_cb; m; m &= m - 1) {
                int r = __builtin_ctz(m);
                const nvn_rbind *b = &sh->rf.b[sh->ab_cb_bix[r]];
                __unsafe_unretained id<MTLBuffer> use;
                uint64_t gpu = cbuf_slot_u(sh, nvn_stage, b, pgen, &use);
                p[b->aid] = gpu;
                za_check(gpu, "argument block address slot", b->aid);
            }
            if (__builtin_expect(cbs_dirty && sh->ab_has_cbsize, 0)) {
                __unsafe_unretained id<MTLBuffer> use;
                uint64_t gpu = cbsize_table_u(nvn_stage, &use);
                p[sh->ab_cbs_aid] = gpu;
                za_check(gpu, "argument block address slot", sh->ab_cbs_aid);
            }
        } else {
            int cnt = ix_ok ? sh->ab_np - 1 : sh->rf.nb;
            const uint8_t *ix = ix_ok ? sh->ab_ix : NULL;
            for (int j = 0; j < cnt; j++) { const nvn_rbind *b = &sh->rf.b[ix ? ix[j] : j]; __unsafe_unretained id<MTLBuffer> use;
                if (b->kind == NVN_RB_CBUF) {
                    if ((unsigned)b->reg < 16 && (dirty_cb != ~0u ? !(dirty_cb >> b->reg & 1u) : g_ubo_sgen[nvn_stage][b->reg] <= kept_ugen)) continue;
                    p[b->aid] = cbuf_slot_u(sh, nvn_stage, b, pgen, &use); }
                else if (b->kind == NVN_RB_CBSIZE) { if (cbs_dirty) p[b->aid] = cbsize_table_u(nvn_stage, &use); else continue; }
                else continue;
                za_check(p[b->aid], "argument block address slot", b->aid); }
        }
    }
    if (__builtin_expect(sh->ab_gmem_aid != 0xff, 0)) {
        p[sh->ab_gmem_aid] = gmem_map_for_encode().gpuAddress;
        gmem_slot_note(&p[sh->ab_gmem_aid], NULL);
        za_check(p[sh->ab_gmem_aid], "argument block address slot", sh->ab_gmem_aid);
    }
}
static inline sh_ab_rw *sh_ab_rw_ensure(__unsafe_unretained NvShader *sh) {
    if (!sh->ab_rw) sh->ab_rw = calloc(1, sizeof *sh->ab_rw);
    return sh->ab_rw;
}
static inline void ab_note_sbufu_rw(__unsafe_unretained NvShader *sh) {
    const sh_ab_rw *rw = sh->ab_rw;
    if (!rw) return;
    for (int i = 0; i < sh->ab_sbufu_rw_n; i++) sbw_note(rw->sbufu_addr[i], rw->sbufu_len[i], SBW_GPU);
    for (int i = 0; i < sh->ab_sbufp_rw_n; i++) if (rw->sbufp_len[i]) sbw_note(rw->sbufp_addr[i], rw->sbufp_len[i], SBW_GPU);
}
static inline int ab_has_rw_replay(__unsafe_unretained NvShader *sh) { return sh->ab_sbufu_rw_n != 0 || sh->ab_sbufp_rw_n != 0; }
// Whether sh has any binding that accesses g_treg / g_sreg / g_psnap / htab under g_rmu during encode_args_slow.
static __attribute__((noinline)) int args_need_rmu_build(__unsafe_unretained NvShader *sh) {
    for (int i = 0; i < sh->rf.nb; i++) {
        switch (sh->rf.b[i].kind) {
            case NVN_RB_CBUF: case NVN_RB_SBUFP: case NVN_RB_UBOP: case NVN_RB_SBUFU: case NVN_RB_SBUFQ:
            case NVN_RB_C1: case NVN_RB_GMEM: case NVN_RB_GMEML: case NVN_RB_SUPPORT: case NVN_RB_CBSIZE:
            case NVN_RB_TBIAS: case NVN_RB_SBLEN: case NVN_RB_PUSH: case NVN_RB_DRV0: case NVN_RB_DRV2:
            case NVN_RB_BORDER: case NVN_RB_GEOMETRY: case NVN_RB_AS:
            case NVN_RB_RT_SCENE: case NVN_RB_RT_PARAMETERS: case NVN_RB_RT_ERRORS:
            case NVN_RB_RT_INSTANCE_SBT: case NVN_RB_RT_BANK0: case NVN_RB_RT_BANK3: case NVN_RB_RT_VFT:
                break;
            default:
                sh->ab_no_rmu = 1;
                return 1;
        }
    }
    sh->ab_no_rmu = 2;
    return 0;
}
static __attribute__((noinline)) int args_uses_push_build(__unsafe_unretained NvShader *sh) {
    for (int i = 0; i < sh->rf.nb; i++) {
        int k = sh->rf.b[i].kind;
        if (k == NVN_RB_PUSH || k == NVN_RB_SBUFQ || k == NVN_RB_IMGQ) { sh->ab_uses_push = 2; return 1; }
    }
    sh->ab_uses_push = 1;
    return 0;
}
static inline __attribute__((always_inline)) int args_uses_push(__unsafe_unretained NvShader *sh) {
    if (__builtin_expect(sh->ab_uses_push != 0, 1)) return sh->ab_uses_push == 2;
    return args_uses_push_build(sh);
}
// Allow-list for incremental dirty-slot patching (encode_args_patch_slots) when TEX / SAMPT / SAMP / SAMPI / SBUFP / CBUF / DRV0 / DRV2 slots change.
static __attribute__((noinline)) int args_slot_patchable_build(__unsafe_unretained NvShader *sh) {
    if (!args_cbuf_only(sh) || sh->rf.tbias_n || (sh->rf.drv_read[0] && sh->mesh_kind)) { sh->ab_sp_ok = 2; return 0; }
    int nt = 0, nst = 0, ns = 0, nsb = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_TEX:
                if ((unsigned)b->reg >= NTEX || nt >= (int)sizeof sh->ab_sp_tex_ix) { sh->ab_sp_ok = 2; return 0; }
                sh->ab_sp_tex_ix[nt++] = (uint8_t)i;
                break;
            case NVN_RB_SAMPT:
                if (b->bw) break;   // border twin: constant dummy_samp_rid() while !has_border (checked at patch time)
                if ((unsigned)b->reg >= NTEX || nst >= (int)sizeof sh->ab_sp_sampt_ix) { sh->ab_sp_ok = 2; return 0; }
                sh->ab_sp_sampt_ix[nst++] = (uint8_t)i;
                break;
            case NVN_RB_SAMP:
                if (b->bw) break;
                if ((unsigned)b->reg >= 128 || ns >= (int)sizeof sh->ab_sp_samp_ix) { sh->ab_sp_ok = 2; return 0; }
                sh->ab_sp_samp_ix[ns++] = (uint8_t)i;
                break;
            case NVN_RB_SAMPI:
                if (b->bw) break;
                if (ns >= (int)sizeof sh->ab_sp_samp_ix) { sh->ab_sp_ok = 2; return 0; }
                sh->ab_sp_samp_ix[ns++] = (uint8_t)i;
                break;
            case NVN_RB_SBUFP:
                if ((unsigned)b->reg >= 16 || nsb >= (int)sizeof sh->ab_sp_ssbo_ix) { sh->ab_sp_ok = 2; return 0; }
                sh->ab_sp_ssbo_ix[nsb++] = (uint8_t)i;
                break;
            case NVN_RB_CBUF: case NVN_RB_CBSIZE: case NVN_RB_C1: case NVN_RB_SUPPORT:
            case NVN_RB_DRV0: case NVN_RB_DRV2: case NVN_RB_PUSH: case NVN_RB_BORDER:
            case NVN_RB_GEOMETRY: case NVN_RB_SBLEN: case NVN_RB_GMEM:
            case NVN_RB_TEXP: case NVN_RB_SAMPP: case NVN_RB_TEXQUERY:
            case NVN_RB_IMG: case NVN_RB_TEXU: case NVN_RB_SAMPU: case NVN_RB_TBUFU: case NVN_RB_SBUFU: case NVN_RB_IMGU:
                break;
            case NVN_RB_IMGP:
                if (b->rw || b->atom) { sh->ab_sp_ok = 2; return 0; }
                break;
            default:
                sh->ab_sp_ok = 2; return 0;
        }
    }
    sh->ab_sp_tex_n = (uint8_t)nt; sh->ab_sp_sampt_n = (uint8_t)nst; sh->ab_sp_samp_n = (uint8_t)ns; sh->ab_sp_ssbo_n = (uint8_t)nsb;
    sh->ab_sp_ok = 1;
    return 1;
}
static inline __attribute__((always_inline)) int args_slot_patchable(__unsafe_unretained NvShader *sh) {
    if (__builtin_expect(g_res_check_on, 0)) return 0;
    if (__builtin_expect(sh->ab_sp_ok != 0, 1)) return sh->ab_sp_ok == 1;
    return args_slot_patchable_build(sh);
}
static inline __attribute__((always_inline)) int ab_block_live(__unsafe_unretained NvShader *sh, int nvn_stage) {
    if (!sh->ab_buf || sh->ab_sbufp_rw_over) return 0;
    if (sh->ab_sblen_skipped && (g_args_sblen_keep || nvn_stage == NVN_RT_RESOURCE_STAGE || atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0)) return 0;
    if (nvn_stage == 5) return sh->ab_epoch == g_arena_epoch && sh->ab_ubs_gen == g_ubs_gen && (!sh->rf.drv_read[0] || !g_dispatch_ind) && (!sh->ab_used_sbq || sh->ab_hu_dgen == g_hu_gen);
    if (sh->ab_pass == g_pass.serial) return 1;
    if (sh->ab_epoch != g_arena_epoch || sh->ab_ubs_gen != g_ubs_gen) return 0;
    if (sh->ab_gmem_aid != 0xff && sh->ab_cbgen != g_cbgen) return 0;
    if (sh->rf.drv_read[0] && (sh->mesh_kind || (nvn_stage == 1 && sh->ab_drv0_samples != (uint8_t)g_pass.samples))) return 0;
    if (sh->rf.htab || g_res_check_on || ((unsigned)nvn_stage < 5 && (((g_fb_stages | g_fb_rebind) >> nvn_stage) & 1u))) return 0;
    if (sh->ab_used_sbq && sh->ab_hu_dgen != g_hu_gen) return 0;
    return 1;
}
// Frame-arena caches for NVN2 push constants (c[24]) and NVN driver constant segments (c0, c2):
// avoids repeated multi-kilobyte arena allocations, memsets, and 300-slot handle walks across draws and stages sharing state.
static struct { uint64_t epoch, gen, gpu; __unsafe_unretained id<MTLBuffer> buf; } g_push_cache[2];
static inline uint64_t push_buf_u(int is_cs, __unsafe_unretained id<MTLBuffer> *use) {
    typeof(g_push_cache[0]) *c = &g_push_cache[is_cs];
    if (__builtin_expect(c->epoch == g_arena_epoch && c->gen == g_push_gen[is_cs] && c->gpu, 1)) {
        *use = c->buf; return c->gpu;
    }
    __unsafe_unretained id<MTLBuffer> db; arena_at at = arena_take_u(sizeof S.push[0], &db);
    memcpy(at.cpu, S.push[is_cs], sizeof S.push[0]);
    c->epoch = g_arena_epoch; c->gen = g_push_gen[is_cs]; c->gpu = at.gpu; c->buf = db;
    *use = db; return at.gpu;
}
static struct { uint64_t epoch, sbgen, asgen, other_gen, gpu; uint32_t binst, samples; uint8_t *cpu; __unsafe_unretained id<MTLBuffer> buf; } g_drv0_cache[NVN_RESOURCE_STAGES];
static __attribute__((noinline)) uint64_t drv0_buf_slow(int nvn_stage, __unsafe_unretained id<MTLBuffer> *use, uint8_t **cpu_out) {
    __unsafe_unretained id<MTLBuffer> db; arena_at at = arena_take_u(DMSH_DRV_SIZE, &db);
    uint8_t *d = at.cpu;
    int base = c0_ssbo_base(nvn_stage, 0);
    uint32_t samp = nvn_stage == 1 ? (uint32_t)g_pass.samples : 0;
    typeof(g_drv0_cache[0]) *c = &g_drv0_cache[nvn_stage];
    if (c->epoch == g_arena_epoch && c->cpu && c->other_gen == g_args_other_gen[nvn_stage] &&
        c->asgen == g_as_gen[nvn_stage] && c->samples == samp) {
        memcpy(d, c->cpu, DMSH_DRV_SIZE);
        if (c->binst != g_draw_binst) memcpy(d + DMSH_C0_BASE_INSTANCE, &g_draw_binst, 4);
        if (c->sbgen != g_ssbo_gen[nvn_stage] && base >= 0) {
            const uint64_t *sbs = g_ssbo_sgen[nvn_stage];
            uint64_t prev = c->sbgen;
            for (int r = 0; r < DMSH_C0_SSBO_SLOTS; r++) if (sbs[r] > prev) {
                uint64_t a = S.ssbo[nvn_stage][r].addr; uint32_t n = (uint32_t)S.ssbo[nvn_stage][r].size;
                memcpy(d + base + DMSH_C0_ROW * r, &a, 8); memcpy(d + base + DMSH_C0_ROW * r + 8, &n, 4);
            }
        }
    } else {
        memset(d, 0, DMSH_DRV_SIZE);
        if (base < 0) RED_ONCE(198, "stage %d shader reads driver segment c0; the storage buffer table base was never measured", nvn_stage);
        else for (int r = 0; r < DMSH_C0_SSBO_SLOTS; r++) { uint64_t a = S.ssbo[nvn_stage][r].addr; uint32_t n = (uint32_t)S.ssbo[nvn_stage][r].size; memcpy(d + base + DMSH_C0_ROW * r, &a, 8); memcpy(d + base + DMSH_C0_ROW * r + 8, &n, 4); }
        const float max_point = 2047.0f; memcpy(d + DMSH_C0_POINT_SIZE, &max_point, 4);
        memcpy(d + DMSH_C0_BASE_INSTANCE, &g_draw_binst, 4);
        if (nvn_stage == 1) c0_sample_rows(d, samp, dm_sdk_ounce());
        if (dm_sdk_ounce()) for (int r = 0; r < DMSH_C0_AS_SLOTS; r++) { uint64_t a = S.acceleration[nvn_stage][r]; memcpy(d + DMSH_C0_AS + 8 * r, &a, 8); }
    }
    c->epoch = g_arena_epoch; c->sbgen = g_ssbo_gen[nvn_stage]; c->asgen = g_as_gen[nvn_stage]; c->other_gen = g_args_other_gen[nvn_stage];
    c->binst = g_draw_binst; c->samples = samp; c->gpu = at.gpu; c->cpu = d; c->buf = db;
    *use = db; if (cpu_out) *cpu_out = d; return at.gpu;
}
static inline uint64_t drv0_buf_u(int nvn_stage, __unsafe_unretained id<MTLBuffer> *use, uint8_t **cpu_out) {
    uint32_t samp = nvn_stage == 1 ? (uint32_t)g_pass.samples : 0;
    typeof(g_drv0_cache[0]) *c = &g_drv0_cache[nvn_stage];
    if (__builtin_expect(c->epoch == g_arena_epoch && c->sbgen == g_ssbo_gen[nvn_stage] && c->asgen == g_as_gen[nvn_stage] &&
                         c->binst == g_draw_binst && c->samples == samp && c->gpu, 1)) {
        *use = c->buf; if (cpu_out) *cpu_out = c->cpu; return c->gpu;
    }
    return drv0_buf_slow(nvn_stage, use, cpu_out);
}
static struct { uint64_t epoch, sbgen, ugen, asgen, other_gen, gpu; uint32_t dim[3]; uint8_t *cpu; __unsafe_unretained id<MTLBuffer> buf; } g_drv0_cs_cache;
static __attribute__((noinline)) uint64_t drv0_cs_buf_slow(__unsafe_unretained id<MTLBuffer> *use) {
    __unsafe_unretained id<MTLBuffer> db; arena_at at = arena_take_u(DMSH_DRV_SIZE, &db);
    uint8_t *d = at.cpu;
    int base = c0_ssbo_base(5, 0);
    int ounce = dm_sdk_ounce();
    if (g_drv0_cs_cache.epoch == g_arena_epoch && g_drv0_cs_cache.cpu &&
        g_drv0_cs_cache.other_gen == g_args_other_gen[5] && g_drv0_cs_cache.asgen == g_as_gen[5]) {
        memcpy(d, g_drv0_cs_cache.cpu, DMSH_DRV_SIZE);
        if (memcmp(g_drv0_cs_cache.dim, g_dispatch_dim, 12) != 0) {
            memcpy(d + DMSH_C0_DISPATCH, g_dispatch_dim, 12);
            if (ounce) memcpy(d + DMSH_C0_DISPATCH_NVN2, g_dispatch_dim, 12);
        }
        if (base >= 0 && g_drv0_cs_cache.sbgen != g_ssbo_gen[5]) {
            uint64_t prev = g_drv0_cs_cache.sbgen;
            for (int r = 0; r < DMSH_C0_SSBO_SLOTS; r++) {
                if (g_ssbo_sgen[5][r] <= prev) continue;
                uint64_t a = S.ssbo[5][r].addr; uint32_t n = (uint32_t)S.ssbo[5][r].size;
                memcpy(d + base + DMSH_C0_ROW * r, &a, 8); memcpy(d + base + DMSH_C0_ROW * r + 8, &n, 4);
            }
        }
        if (g_drv0_cs_cache.ugen != g_args_ugen[5]) {
            uint64_t prev = g_drv0_cs_cache.ugen;
            for (int r = 0; r < DMSH_C0_CS_UBO_SLOTS; r++) {
                if (g_ubo_sgen[5][r] <= prev) continue;
                uint64_t a = S.ubo[5][r].addr; uint32_t n = (uint32_t)S.ubo[5][r].size; if (ounce) a = ucb_handle(a, n);
                memcpy(d + DMSH_C0_CS_UBO + DMSH_C0_ROW * r, &a, 8); memcpy(d + DMSH_C0_CS_UBO + DMSH_C0_ROW * r + 8, &n, 4);
            }
        }
    } else {
        memset(d, 0, DMSH_DRV_SIZE);
        if (base < 0) RED_ONCE(198, "stage %d shader reads driver segment c0; the storage buffer table base was never measured", 5);
        else for (int r = 0; r < DMSH_C0_SSBO_SLOTS; r++) { uint64_t a = S.ssbo[5][r].addr; uint32_t n = (uint32_t)S.ssbo[5][r].size; memcpy(d + base + DMSH_C0_ROW * r, &a, 8); memcpy(d + base + DMSH_C0_ROW * r + 8, &n, 4); }
        memcpy(d + DMSH_C0_DISPATCH, g_dispatch_dim, 12);
        if (ounce) memcpy(d + DMSH_C0_DISPATCH_NVN2, g_dispatch_dim, 12);
        for (int r = 0; r < DMSH_C0_CS_UBO_SLOTS; r++) { uint64_t a = S.ubo[5][r].addr; uint32_t n = (uint32_t)S.ubo[5][r].size; if (ounce) a = ucb_handle(a, n); memcpy(d + DMSH_C0_CS_UBO + DMSH_C0_ROW * r, &a, 8); memcpy(d + DMSH_C0_CS_UBO + DMSH_C0_ROW * r + 8, &n, 4); }
        if (ounce) for (int r = 0; r < DMSH_C0_AS_SLOTS; r++) { uint64_t a = S.acceleration[5][r]; memcpy(d + DMSH_C0_AS + 8 * r, &a, 8); }
    }
    g_drv0_cs_cache.epoch = g_arena_epoch; g_drv0_cs_cache.sbgen = g_ssbo_gen[5]; g_drv0_cs_cache.ugen = g_args_ugen[5];
    g_drv0_cs_cache.asgen = g_as_gen[5]; g_drv0_cs_cache.other_gen = g_args_other_gen[5];
    memcpy(g_drv0_cs_cache.dim, g_dispatch_dim, 12); g_drv0_cs_cache.gpu = at.gpu; g_drv0_cs_cache.cpu = d; g_drv0_cs_cache.buf = db;
    *use = db; return at.gpu;
}
static inline uint64_t drv0_cs_buf_u(__unsafe_unretained id<MTLBuffer> *use) {
    if (__builtin_expect(g_drv0_cs_cache.epoch == g_arena_epoch && g_drv0_cs_cache.sbgen == g_ssbo_gen[5] &&
                         g_drv0_cs_cache.ugen == g_args_ugen[5] && g_drv0_cs_cache.asgen == g_as_gen[5] &&
                         g_drv0_cs_cache.dim[0] == g_dispatch_dim[0] && g_drv0_cs_cache.dim[1] == g_dispatch_dim[1] &&
                         g_drv0_cs_cache.dim[2] == g_dispatch_dim[2] && g_drv0_cs_cache.gpu, 1)) {
        *use = g_drv0_cs_cache.buf; return g_drv0_cs_cache.gpu;
    }
    return drv0_cs_buf_slow(use);
}
static struct { uint64_t epoch, tgen, sgen, igen, other_gen, gpu; int tex_base, samp_base; uint8_t *cpu; __unsafe_unretained id<MTLBuffer> buf; } g_drv2_cache[NVN_RESOURCE_STAGES][2][2];
static __attribute__((noinline)) uint64_t drv2_buf_slow(int nvn_stage, int dyn, int pool, __unsafe_unretained id<MTLBuffer> *use) {
    typeof(g_drv2_cache[0][0][0]) *c = &g_drv2_cache[nvn_stage][dyn != 0][pool != 0];
    __unsafe_unretained id<MTLBuffer> db; arena_at at = arena_take_u(DMSH_DRV_SIZE, &db);
    uint8_t *d = at.cpu;
    const uint64_t *tx = S.tex[nvn_stage], *im = S.img[nvn_stage];
    #define C2_HANDLE(h) ((uint32_t)(pool ? (h) : bound_handle(h)))
    if (c->epoch == g_arena_epoch && c->cpu && c->other_gen == g_args_other_gen[nvn_stage] &&
        c->tex_base == S.tex_base && c->samp_base == S.samp_base && c->igen == g_img_gen[nvn_stage]) {
        memcpy(d, c->cpu, DMSH_DRV_SIZE);
        if (c->tgen != g_tex_gen[nvn_stage]) {
            const uint64_t *ts = g_tex_sgen[nvn_stage];
            uint64_t prev = c->tgen;
            for (int r = 0; r < DMSH_C2_TEX_SLOTS; r++) {
                if (ts[r] <= prev) continue;
                uint32_t v;
                if (r >= 32 && r - 32 < DMSH_C2_IMG_SLOTS && im[r - 32]) v = C2_HANDLE(im[r - 32]);
                else v = !dyn ? C2_HANDLE(tx[r]) : !(uint32_t)tx[r] ? 0 : (uint32_t)r | (uint32_t)r << 20;
                memcpy(d + DMSH_C2_TEX + DMSH_C2_ROW * r, &v, 4);
            }
            for (int r = 0; r < DMSH_C2_SEP_SLOTS; r++) {
                if (ts[NVN_SEPTEX_SLOT0 + r] <= prev) continue;
                uint64_t h = tx[NVN_SEPTEX_SLOT0 + r];
                uint32_t v = !dyn ? C2_HANDLE(h) : h ? (uint32_t)r : 0;
                memcpy(d + DMSH_C2_SEPTEX + DMSH_C2_ROW * r, &v, 4);
            }
        }
        if (c->sgen != g_samp_gen[nvn_stage]) {
            const uint64_t *ss = g_samp_sgen[nvn_stage];
            uint64_t prev = c->sgen;
            for (int r = 0; r < DMSH_C2_SEP_SLOTS; r++) {
                if (ss[r] <= prev) continue;
                uint64_t h = S.samp[nvn_stage][r];
                uint32_t v = !dyn ? C2_HANDLE(h) : h ? (uint32_t)r << 20 : 0;
                memcpy(d + DMSH_C2_SAMP + DMSH_C2_ROW * r, &v, 4);
            }
        }
    } else {
        memset(d, 0, DMSH_DRV_SIZE);
        for (int r = 0; r < DMSH_C2_IMG_SLOTS; r++) { uint32_t ih = C2_HANDLE(im[r]); memcpy(d + DMSH_C2_IMG + DMSH_C2_ROW * r, &ih, 4); }
        for (int r = 0; r < DMSH_C2_TEX_SLOTS; r++) {
            if (r >= 32 && (!tx[r] || (r - 32 < DMSH_C2_IMG_SLOTS && im[r - 32]))) continue;
            uint32_t v = !dyn ? C2_HANDLE(tx[r]) : !(uint32_t)tx[r] ? 0 : (uint32_t)r | (uint32_t)r << 20; memcpy(d + DMSH_C2_TEX + DMSH_C2_ROW * r, &v, 4); }
        for (int r = 0; r < DMSH_C2_SEP_SLOTS; r++) { uint64_t h = tx[NVN_SEPTEX_SLOT0 + r]; uint32_t v = !dyn ? C2_HANDLE(h) : h ? (uint32_t)r : 0; memcpy(d + DMSH_C2_SEPTEX + DMSH_C2_ROW * r, &v, 4); }
        for (int r = 0; r < DMSH_C2_SEP_SLOTS; r++) { uint64_t h = S.samp[nvn_stage][r]; uint32_t v = !dyn ? C2_HANDLE(h) : h ? (uint32_t)r << 20 : 0; memcpy(d + DMSH_C2_SAMP + DMSH_C2_ROW * r, &v, 4); }
    }
    #undef C2_HANDLE
    c->epoch = g_arena_epoch; c->tgen = g_tex_gen[nvn_stage]; c->sgen = g_samp_gen[nvn_stage]; c->igen = g_img_gen[nvn_stage]; c->other_gen = g_args_other_gen[nvn_stage];
    c->tex_base = S.tex_base; c->samp_base = S.samp_base; c->gpu = at.gpu; c->cpu = d; c->buf = db;
    *use = db; return at.gpu;
}
static inline uint64_t drv2_buf_u(int nvn_stage, int dyn, int pool, __unsafe_unretained id<MTLBuffer> *use) {
    typeof(g_drv2_cache[0][0][0]) *c = &g_drv2_cache[nvn_stage][dyn != 0][pool != 0];
    if (__builtin_expect(c->epoch == g_arena_epoch && c->tgen == g_tex_gen[nvn_stage] && c->sgen == g_samp_gen[nvn_stage] &&
                         c->igen == g_img_gen[nvn_stage] && c->tex_base == S.tex_base && c->samp_base == S.samp_base && c->gpu, 1)) {
        *use = c->buf; return c->gpu;
    }
    return drv2_buf_slow(nvn_stage, dyn, pool, use);
}
// Allow-list for incremental push-constant patching (encode_args_patch_push) when OP_PUSH_CONST (and optionally CBUF / binst) moved while all other bindings stayed clean.
static __attribute__((noinline)) int args_push_patchable_build(__unsafe_unretained NvShader *sh) {
    if (!args_cbuf_only(sh)) { sh->ab_push_ok = 2; return 0; }
    int np = 0, nq = 0, rw_q = 0, sblen_aid = 0xff, sblen_n = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_PUSH:
                if (np >= (int)sizeof sh->ab_push_aid || b->aid >= 255) { sh->ab_push_ok = 2; return 0; }
                sh->ab_push_aid[np++] = (uint8_t)b->aid;
                break;
            case NVN_RB_SBUFQ:
                if (nq >= (int)sizeof sh->ab_push_sbufq_ix || (b->rw && rw_q++ >= 8)) { sh->ab_push_ok = 2; return 0; }
                sh->ab_push_sbufq_ix[nq++] = (uint8_t)i;
                break;
            case NVN_RB_SBLEN:
                if (sblen_n++ || b->aid >= 255) { sh->ab_push_ok = 2; return 0; }
                sblen_aid = b->aid;
                break;
            case NVN_RB_IMGQ:
                sh->ab_push_ok = 2; return 0;
            case NVN_RB_SBUFU:
                if (b->rw) { sh->ab_push_ok = 2; return 0; }   // keep ab_sbufu_rw_* exclusive to SBUFQ on this path
                break;
            case NVN_RB_IMG: case NVN_RB_IMGU:
                if (b->rw || b->atom) { sh->ab_push_ok = 2; return 0; }
                break;
            default: break;
        }
    }
    if (!np && !nq) { sh->ab_push_ok = 2; return 0; }
    if (sh->rf.sblen && nq && sblen_aid == 0xff) { sh->ab_push_ok = 2; return 0; }
    sh->ab_push_n = (uint8_t)np; sh->ab_push_sbufq_n = (uint8_t)nq; sh->ab_push_sblen_aid = (uint8_t)sblen_aid;
    sh->ab_push_ok = 1;
    return 1;
}
static inline __attribute__((always_inline)) int args_push_patchable(__unsafe_unretained NvShader *sh) {
    if (__builtin_expect(g_res_check_on, 0)) return 0;
    if (__builtin_expect(sh->ab_push_ok != 0, 1)) return sh->ab_push_ok == 1;
    return args_push_patchable_build(sh);
}
static __attribute__((noinline)) int encode_args_patch_push(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex) {
    if (__builtin_expect((unsigned)nvn_stage >= NVN_RESOURCE_STAGES, 0)) return 0;
    uint64_t kept_ugen = sh->ab_ugen;
    if (!args_hu_clean(sh, nvn_stage, kept_ugen)) return 0;
    if (__builtin_expect(!sh->ab_np, 0)) ab_ix_build(sh);
    int binst_dirty = nvn_stage != 5 && sh->rf.drv_read[0] && sh->ab_binst != g_draw_binst;
    int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                        (kept_ugen != g_args_ugen[5] || sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
    if ((binst_dirty && (sh->mesh_kind || sh->ab_drv0_aid == 0xff)) ||
        (cs_drv0_dirty && (g_dispatch_ind || sh->ab_drv0_aid == 0xff))) return 0;
    int nq = sh->ab_push_sbufq_n;
    int need_sblen = sh->rf.sblen && nq && !sh->ab_sblen_skipped;
    if (need_sblen && (!sh->ab_sblen_cpu || sh->ab_sblen_epoch != g_arena_epoch || sh->ab_push_sblen_aid == 0xff)) return 0;
    // Resolve every SBUFQ address before allocating from the arena so any unmapped / special-case bailout leaves sh->ab_* untouched.
    int is_cs = nvn_stage == 5;
    const uint8_t *pb = S.push[is_cs];
    uint64_t pgen = pool_gen_cur();
    int can_vbp = pc_tp() == g_pc_rep_tp;
    uint64_t q_gpu[24], q_mo[24], q_blen[24], q_addr[24];
    for (int j = 0; j < nq; j++) {
        const nvn_rbind *b = &sh->rf.b[sh->ab_push_sbufq_ix[j]];
        uint64_t addr = 0;
        if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
        addr = ucb_handle_addr(addr);
        if (!addr) {
            sb_note_addr(sh, b, 0, 0, 0);
            if (sh->rf.sblen && sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) return 0;
            q_gpu[j] = dummy_buf_gpu(); q_mo[j] = 0; q_blen[j] = 0; q_addr[j] = 0;
            continue;
        }
        void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int whole_ord = 0, hit = 0;
        if (can_vbp) {
            const pc_ent *vc = vbp_lookup_ref(pgen, addr, MTL_LEN_UNKNOWN, &gpu);
            if (vc) { mb = (__bridge void *)vc->buf; mo = addr - vc->base; blen = vc->blen; whole_ord = vc->whole_ord; hit = 1; }
        }
        if (!hit) {
            hit = mtl_lookup_why_ex(addr, MTL_LEN_UNKNOWN, "SBUFQ", &mb, &mo, &gpu, &blen, &whole_ord);
            if (!hit) return 0;   // unmapped sparse page or unknown pool: full path handles logging and dummy binding
            if (can_vbp) { const pc_ent *c = pc_get(addr, MTL_LEN_UNKNOWN); if (c && c->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(pgen, addr, c); }
        }
        sb_note_addr(sh, b, addr, 1, whole_ord);
        if (sh->rf.sblen && sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) return 0;
        q_gpu[j] = gpu; q_mo[j] = mo; q_blen[j] = blen; q_addr[j] = addr;
    }
    int ix_ok = sh->ab_np != 0xff;
    int ubo_moved = kept_ugen != g_args_ugen[nvn_stage];
    int cbs_dirty = ubo_moved && (!ix_ok || (sh->ab_has_cbsize && (sh->ab_cbs_gen != g_cbsize_gen[nvn_stage] || sh->ab_cbs_epoch != g_arena_epoch)));
    unsigned dirty_cb = 0;
    if (ubo_moved) {
        if (__builtin_expect(ix_ok && !sh->ab_cb_other, 1)) {
            for (unsigned m = sh->ab_cb_mask; m; m &= m - 1) {
                int r = __builtin_ctz(m);
                if (g_ubo_sgen[nvn_stage][r] > kept_ugen) dirty_cb |= 1u << r;
            }
        } else dirty_cb = ~0u;
    }
    NSUInteger arg_len = shader_arg_len(sh);
    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(arg_len, &ab); size_t off = at.off;
    uint64_t ab_gpu = at.gpu;
    uint64_t *p = (uint64_t *)(void *)at.cpu;
    memcpy(p, sh->ab_cpu, arg_len);
    if (sh->ab_push_n) {
        __unsafe_unretained id<MTLBuffer> use; uint64_t pgpu = push_buf_u(is_cs, &use);
        for (int j = 0; j < sh->ab_push_n; j++) {
            p[sh->ab_push_aid[j]] = pgpu;
            za_check(pgpu, "argument block address slot", sh->ab_push_aid[j]);
        }
    }
    uint32_t *sblen = NULL;
    if (need_sblen) {
        __unsafe_unretained id<MTLBuffer> sb; arena_at sat = arena_take_u(DMSH_SBLEN_BYTES, &sb); (void)sb;
        sblen = (uint32_t *)(void *)sat.cpu; memcpy(sblen, sh->ab_sblen_cpu, DMSH_SBLEN_BYTES);
        p[sh->ab_push_sblen_aid] = sat.gpu;
        za_check(sat.gpu, "argument block address slot", sh->ab_push_sblen_aid);
    }
    int rw_n = 0;
    sh_ab_rw *rw = NULL;
    for (int j = 0; j < nq; j++) {
        const nvn_rbind *b = &sh->rf.b[sh->ab_push_sbufq_ix[j]];
        p[b->aid] = q_gpu[j];
        za_check(q_gpu[j], "argument block address slot", b->aid);
        if (sblen) sblen_put_len(sblen, b, q_blen[j], q_mo[j]);
        if (b->rw && q_addr[j]) {
            uint64_t wlen = q_blen[j] > q_mo[j] ? q_blen[j] - q_mo[j] : 0;
            sbw_note(q_addr[j], wlen, SBW_GPU);
            if (!rw) rw = sh_ab_rw_ensure(sh);
            if (rw) { rw->sbufu_addr[rw_n] = q_addr[j]; rw->sbufu_len[rw_n] = wlen; rw_n++; }
            else sh->ab_sbufp_rw_over = 1;
        }
    }
    sh->ab_sbufu_rw_n = (uint8_t)rw_n;
    if (__builtin_expect(sh->ab_sbufp_rw_n != 0 && sh->ab_rw != NULL, 0)) {
        const sh_ab_rw *prw = sh->ab_rw;
        for (int i = 0; i < sh->ab_sbufp_rw_n; i++) if (prw->sbufp_len[i]) sbw_note(prw->sbufp_addr[i], prw->sbufp_len[i], SBW_GPU);
    }
    encode_args_patch_cb_slots(p, sh, nvn_stage, kept_ugen, dirty_cb, cbs_dirty, ix_ok);
    if (__builtin_expect(binst_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db; uint8_t *dcpu = NULL;
        uint64_t dgpu = drv0_buf_u(nvn_stage, &db, &dcpu);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_drv0_cpu = dcpu; sh->ab_drv0_epoch = g_arena_epoch; sh->ab_binst = g_draw_binst;
    } else if (__builtin_expect(cs_drv0_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db;
        uint64_t dgpu = drv0_cs_buf_u(&db);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_asgen = g_as_gen[5]; memcpy(sh->ab_cs_dim, g_dispatch_dim, 12);
    }
    bind_args(en, nvn_stage, metal_vertex, ab, ab_gpu, off, sh->rf.abi);
    sh->ab_buf = ab; sh->ab_cpu = at.cpu; sh->ab_gpu = ab_gpu; sh->ab_off = off; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_cbgen = g_cbgen;
    sh->ab_push_gen = g_push_gen[is_cs]; sh->ab_gen = g_args_gen[nvn_stage]; sh->ab_bind_gen = g_args_bind_gen[nvn_stage];
    sh->ab_ugen = g_args_ugen[nvn_stage]; sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch;
    if (sblen) { sh->ab_sblen_cpu = sblen; sh->ab_sblen_epoch = g_arena_epoch; }
    g_args_wrote[nvn_stage] = g_args_seq;
    g_stat_args_patch++;
    return 1;
}
static __attribute__((noinline)) int encode_args_patch_slots(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, int render_binding) {
    if (__builtin_expect((unsigned)nvn_stage >= NVN_RESOURCE_STAGES, 0)) return 0;
    uint64_t kept_ugen = sh->ab_ugen, kept_tgen = sh->ab_tgen, kept_sgen = sh->ab_sgen, kept_sbgen = sh->ab_sbgen;
    if (!args_hu_clean(sh, nvn_stage, kept_ugen)) return 0;
    if (__builtin_expect(!sh->ab_np, 0)) ab_ix_build(sh);
    int ix_ok = sh->ab_np != 0xff;
    int drv0_dirty = sh->rf.drv_read[0] &&
                     (nvn_stage == 5 ? (kept_sbgen != g_ssbo_gen[5] || kept_ugen != g_args_ugen[5] || sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0)
                                     : (kept_sbgen != g_ssbo_gen[nvn_stage] || sh->ab_asgen != g_as_gen[nvn_stage] || sh->ab_binst != g_draw_binst));
    if (drv0_dirty && ((nvn_stage == 5 && g_dispatch_ind) || sh->mesh_kind || sh->ab_drv0_aid == 0xff)) return 0;
    int drv2_dirty = sh->rf.drv_read[2] && (kept_tgen != g_tex_gen[nvn_stage] || kept_sgen != g_samp_gen[nvn_stage] || sh->ab_igen != g_img_gen[nvn_stage]);
    if (drv2_dirty && sh->ab_drv2_aid == 0xff) return 0;
    int has_border = sh->rf.border && (atomic_load_explicit(&g_border_any, memory_order_relaxed) || border_keep_on());
    if (has_border && (kept_tgen != g_tex_gen[nvn_stage] || kept_sgen != g_samp_gen[nvn_stage])) return 0;
    uint32_t dirty_tex = 0, dirty_sampt = 0, dirty_samp = 0, dirty_ssbo = 0;
    if (kept_tgen != g_tex_gen[nvn_stage]) {
        const uint64_t *ts = g_tex_sgen[nvn_stage];
        for (int j = 0; j < sh->ab_sp_tex_n; j++) if (ts[sh->rf.b[sh->ab_sp_tex_ix[j]].reg] > kept_tgen) dirty_tex |= 1u << j;
        for (int j = 0; j < sh->ab_sp_sampt_n; j++) if (ts[sh->rf.b[sh->ab_sp_sampt_ix[j]].reg] > kept_tgen) dirty_sampt |= 1u << j;
    }
    if (kept_sgen != g_samp_gen[nvn_stage]) {
        const uint64_t *ss = g_samp_sgen[nvn_stage];
        for (int j = 0; j < sh->ab_sp_samp_n; j++) {
            const nvn_rbind *b = &sh->rf.b[sh->ab_sp_samp_ix[j]];
            if (b->kind == NVN_RB_SAMP && ss[b->reg] > kept_sgen) dirty_samp |= 1u << j;
        }
    }
    int has_rect = atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed);
    if (dirty_tex && sh->ab_sp_samp_n) {
        // A separate sampler paired with a changed texture (ptex) may switch rect or lone-aniso state.
        const uint64_t *ts = g_tex_sgen[nvn_stage];
        for (int j = 0; j < sh->ab_sp_samp_n; j++) {
            const nvn_rbind *b = &sh->rf.b[sh->ab_sp_samp_ix[j]];
            if (b->ptex && b->ptex <= sh->rf.nb && sh->rf.b[b->ptex - 1].kind == NVN_RB_TEX) {
                int treg = sh->rf.b[b->ptex - 1].reg;
                if ((unsigned)treg < NTEX && ts[treg] > kept_tgen) dirty_samp |= 1u << j;
            }
        }
    }
    if (kept_sbgen != g_ssbo_gen[nvn_stage]) {
        const uint64_t *sbs = g_ssbo_sgen[nvn_stage];
        for (int j = 0; j < sh->ab_sp_ssbo_n; j++) if (sbs[sh->rf.b[sh->ab_sp_ssbo_ix[j]].reg] > kept_sbgen) dirty_ssbo |= 1u << j;
    }
    int need_sblen = dirty_ssbo && sh->rf.sblen && !sh->ab_sblen_skipped;
    if (need_sblen && (!sh->ab_sblen_cpu || sh->ab_sblen_epoch != g_arena_epoch || sh->ab_sblen_aid == 0xff)) return 0;
    if (dirty_ssbo && sh->rf.sblen && sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) return 0;
    if ((dirty_tex || dirty_sampt || dirty_samp) && (unsigned)nvn_stage < 5 && (g_fb_stages >> nvn_stage & 1u) && g_fb_n) return 0;
    int ubo_moved = kept_ugen != g_args_ugen[nvn_stage];
    int cbs_dirty = ubo_moved && (!ix_ok || (sh->ab_has_cbsize && (sh->ab_cbs_gen != g_cbsize_gen[nvn_stage] || sh->ab_cbs_epoch != g_arena_epoch)));
    unsigned dirty_cb = 0;
    if (ubo_moved) {
        if (__builtin_expect(ix_ok && !sh->ab_cb_other, 1)) {
            for (unsigned m = sh->ab_cb_mask; m; m &= m - 1) {
                int r = __builtin_ctz(m);
                if (g_ubo_sgen[nvn_stage][r] > kept_ugen) dirty_cb |= 1u << r;
            }
        } else dirty_cb = ~0u;
    }
    // Zero-copy fast path: none of this shader's own bound slots changed (only unrelated slots on the same stage moved).
    if (!dirty_tex && !dirty_sampt && !dirty_samp && !dirty_ssbo && !dirty_cb && !cbs_dirty && !drv0_dirty && !drv2_dirty) {
        if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
        bind_args(en, nvn_stage, metal_vertex, sh->ab_buf, sh->ab_gpu, sh->ab_off, sh->rf.abi);
        sh->ab_gen = g_args_gen[nvn_stage]; sh->ab_bind_gen = g_args_bind_gen[nvn_stage]; sh->ab_tgen = g_tex_gen[nvn_stage]; sh->ab_sgen = g_samp_gen[nvn_stage]; sh->ab_sbgen = g_ssbo_gen[nvn_stage]; sh->ab_ugen = g_args_ugen[nvn_stage];
        g_stat_args_reuse++;
        return 1;
    }
    // Resolve dirty slots before allocating from the arena so any special-case bailout leaves sh->ab_* untouched.
    uint64_t tex_val[24], sampt_val[24], samp_val[16], ssbo_val[16], ssbo_blen[16], ssbo_mo[16], ssbo_wlen[16], ssbo_waddr[16];
    uint8_t ssbo_is_rw[16];
    uint64_t pgen = pool_gen_cur();
    if (dirty_ssbo) {
        int sbq_check = nvn_stage == 5 && mtl_sb_snap_on() && g_sbq_cur_tab != NULL;
        for (uint32_t m = dirty_ssbo; m; m &= m - 1) {
            int j = __builtin_ctz(m);
            const nvn_rbind *b = &sh->rf.b[sh->ab_sp_ssbo_ix[j]];
            int reg = b->reg;
            const p_bind_buf *u = &S.ssbo[nvn_stage][reg];
            int is_rw = b->rw && !(reg < 32 && (sh->sb_ro >> reg & 1));
            ssbo_is_rw[j] = (uint8_t)is_rw; ssbo_waddr[j] = 0; ssbo_wlen[j] = 0; ssbo_blen[j] = 0; ssbo_mo[j] = 0;
            void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int hit = 0;
            if (u->addr) {
                int can_vbp = u->size && pc_tp() == g_pc_rep_tp;
                if (can_vbp) {
                    const pc_ent *vc = vbp_lookup_ref(pgen, u->addr, u->size, &gpu);
                    if (vc) { mb = (__bridge void *)vc->buf; mo = u->addr - vc->base; blen = vc->blen; hit = 1; }
                }
                if (!hit) {
                    hit = u->size ? mtl_gpu_addr_len(u->addr, u->size, &mb, &mo, &gpu, &blen)
                                  : mtl_gpu_addr_len_why(u->addr, MTL_LEN_UNKNOWN, &mb, &mo, &gpu, &blen, "SBUFP size=0");
                    if (hit && can_vbp) { const pc_ent *c = pc_get(u->addr, u->size); if (c && c->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(pgen, u->addr, c); }
                }
            }
            uint64_t room = hit && blen > mo ? blen - mo : 0;
            if (u->addr && u->size && (!hit || u->size > room)) return 0;   // partial / sparse storage: full path
            sb_note(sh, b, u, room);
            if (sh->rf.sblen && sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) return 0;
            if (hit && sbq_check && !is_rw && u->size && u->size <= SBQ_MAX && sbq_find(sh, u->addr, u->size)) return 0;
            ssbo_val[j] = hit ? gpu : dummy_buf_gpu();
            if (hit) { ssbo_blen[j] = blen; ssbo_mo[j] = mo; }
            if (hit && is_rw) { ssbo_waddr[j] = u->addr; ssbo_wlen[j] = MIN(sbw_len(u->size, mb, mo), room); }
        }
    }
    if (dirty_tex || dirty_sampt || dirty_samp) {
        os_unfair_lock_lock(&g_rmu);
        for (uint32_t m = dirty_tex; m; m &= m - 1) {
            int j = __builtin_ctz(m);
            const nvn_rbind *b = &sh->rf.b[sh->ab_sp_tex_ix[j]];
            int tid = bound_tex_id(bound_tex(nvn_stage, b->reg));
            void *tv = NULL; uint8_t vtt = 0; uint32_t vpf = 0;
            uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, &vpf) : 0;
            if (tv) {
                __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
                if (!treg_fam_valid(tid, t) || vtt == (uint8_t)MTLTextureTypeTextureBuffer || b->dtt == (uint8_t)MTLTextureTypeTextureBuffer) {
                    os_unfair_lock_unlock(&g_rmu);
                    return 0;
                }
                if (vtt != b->dtt) {
                    uint64_t r2 = 0; id<MTLTexture> v = tex_fit(tid, t, (MTLTextureType)b->dtt, b->dpf, &r2);
                    if (v) { t = v; trid = r2; vtt = (uint8_t)v.textureType; vpf = (uint32_t)v.pixelFormat; }
                    else tex_mis_note(sh, nvn_stage, b->reg, tid, t, (MTLTextureType)b->dtt, "bound as is");
                }
                if (b->dpf == NVN_DPF_FLOAT && mtl_pf_dpf((MTLPixelFormat)vpf) != NVN_DPF_FLOAT) {
                    uint64_t r2 = 0; id<MTLTexture> v = tex_float_fit(tid, t, &r2);
                    if (v) { t = v; trid = r2; }
                }
                tex_val[j] = trid;
            } else {
                tex_val[j] = g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3];
            }
        }
        for (uint32_t m = dirty_sampt; m; m &= m - 1) {
            int j = __builtin_ctz(m);
            const nvn_rbind *b = &sh->rf.b[sh->ab_sp_sampt_ix[j]];
            int sid = bound_samp_id(bound_handle(S.tex[nvn_stage][b->reg]));
            __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
            uint64_t srid = ss ? samp_rid(sid) : dummy_samp_rid();
            if (ss && (has_rect || (sid > 0 && g_srid_g[sid]))) {
                int tid = samp_tex_id(sh, nvn_stage, b);
                if (tid >= 0 && treg_is_rect(tid)) { os_unfair_lock_unlock(&g_rmu); return 0; }
                if (tid >= 0 && sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) { srid = g_srid_g[sid]; aniso_lone_log(sh, nvn_stage, sid); }
            }
            sampt_val[j] = srid;
        }
        for (uint32_t m = dirty_samp; m; m &= m - 1) {
            int j = __builtin_ctz(m);
            const nvn_rbind *b = &sh->rf.b[sh->ab_sp_samp_ix[j]];
            int sid = b->kind == NVN_RB_SAMPI ? (b->reg ? b->reg + S.samp_base : SAMP_POOL_ZERO)
                                              : (int)(bound_handle(S.samp[nvn_stage][b->reg]) >> 20);
            __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
            uint64_t srid = ss ? samp_rid(sid) : dummy_samp_rid();
            if (ss && (has_rect || (sid > 0 && g_srid_g[sid]))) {
                int tid = samp_tex_id(sh, nvn_stage, b);
                if (tid >= 0 && treg_is_rect(tid)) { os_unfair_lock_unlock(&g_rmu); return 0; }
                if (tid >= 0 && sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) { srid = g_srid_g[sid]; aniso_lone_log(sh, nvn_stage, sid); }
            }
            samp_val[j] = srid;
        }
        os_unfair_lock_unlock(&g_rmu);
        if (__builtin_expect(render_binding && (id)g_enc != en, 0)) return -1;
    }
    NSUInteger arg_len = shader_arg_len(sh);
    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(arg_len, &ab); size_t off = at.off;
    uint64_t ab_gpu = at.gpu;
    uint64_t *p = (uint64_t *)(void *)at.cpu;
    memcpy(p, sh->ab_cpu, arg_len);
    for (uint32_t m = dirty_tex; m; m &= m - 1) {
        int j = __builtin_ctz(m);
        p[sh->rf.b[sh->ab_sp_tex_ix[j]].aid] = tex_val[j];
    }
    for (uint32_t m = dirty_sampt; m; m &= m - 1) {
        int j = __builtin_ctz(m);
        p[sh->rf.b[sh->ab_sp_sampt_ix[j]].aid] = sampt_val[j];
    }
    for (uint32_t m = dirty_samp; m; m &= m - 1) {
        int j = __builtin_ctz(m);
        p[sh->rf.b[sh->ab_sp_samp_ix[j]].aid] = samp_val[j];
    }
    uint32_t *sblen = NULL;
    if (need_sblen) {
        __unsafe_unretained id<MTLBuffer> sb; arena_at sat = arena_take_u(DMSH_SBLEN_BYTES, &sb); (void)sb;
        sblen = (uint32_t *)(void *)sat.cpu; memcpy(sblen, sh->ab_sblen_cpu, DMSH_SBLEN_BYTES);
        p[sh->ab_sblen_aid] = sat.gpu;
        za_check(sat.gpu, "argument block address slot", sh->ab_sblen_aid);
    }
    for (uint32_t m = dirty_ssbo; m; m &= m - 1) {
        int j = __builtin_ctz(m);
        const nvn_rbind *b = &sh->rf.b[sh->ab_sp_ssbo_ix[j]];
        p[b->aid] = ssbo_val[j];
        za_check(ssbo_val[j], "argument block address slot", b->aid);
        if (sblen && b->sbx) sblen_put_len(sblen, b, ssbo_blen[j], ssbo_mo[j]);
        if (ssbo_is_rw[j] && sh->ab_rw) {
            sh_ab_rw *rw = sh->ab_rw;
            for (int k = 0; k < sh->ab_sbufp_rw_n; k++) {
                if (rw->sbufp_reg[k] == (uint8_t)b->reg) { rw->sbufp_addr[k] = ssbo_waddr[j]; rw->sbufp_len[k] = ssbo_wlen[j]; }
            }
        }
    }
    encode_args_patch_cb_slots(p, sh, nvn_stage, kept_ugen, dirty_cb, cbs_dirty, ix_ok);
    if (drv0_dirty) {
        __unsafe_unretained id<MTLBuffer> db; uint8_t *dcpu = NULL;
        uint64_t dgpu = nvn_stage == 5 ? drv0_cs_buf_u(&db) : drv0_buf_u(nvn_stage, &db, &dcpu);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        if (nvn_stage != 5) { sh->ab_drv0_cpu = dcpu; sh->ab_drv0_epoch = g_arena_epoch; sh->ab_binst = g_draw_binst; }
        else memcpy(sh->ab_cs_dim, g_dispatch_dim, 12);
        sh->ab_asgen = g_as_gen[nvn_stage];
    }
    if (drv2_dirty) {
        __unsafe_unretained id<MTLBuffer> db;
        uint64_t dgpu = drv2_buf_u(nvn_stage, sh->rf.dyn, sh->rf.pool, &db);
        p[sh->ab_drv2_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv2_aid);
        sh->ab_igen = g_img_gen[nvn_stage];
    }
    if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
    bind_args(en, nvn_stage, metal_vertex, ab, ab_gpu, off, sh->rf.abi);
    sh->ab_buf = ab; sh->ab_cpu = at.cpu; sh->ab_gpu = ab_gpu; sh->ab_off = off; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_cbgen = g_cbgen;
    sh->ab_gen = g_args_gen[nvn_stage]; sh->ab_bind_gen = g_args_bind_gen[nvn_stage]; sh->ab_tgen = g_tex_gen[nvn_stage]; sh->ab_sgen = g_samp_gen[nvn_stage]; sh->ab_sbgen = g_ssbo_gen[nvn_stage];
    sh->ab_ugen = g_args_ugen[nvn_stage]; sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch;
    if (sblen) { sh->ab_sblen_cpu = sblen; sh->ab_sblen_epoch = g_arena_epoch; }
    g_args_wrote[nvn_stage] = g_args_seq;
    g_stat_args_patch++;
    return 1;
}
// Differential patching when a handle-bearing UBO moved and only a subset of plain TEXU/SAMPU/RO-SBUFU handles changed:
// diffs sh_hu_snap outside g_rmu, resolves only the changed handles under a minimal g_rmu critical section, and patches
// those slots + dirty CBUFs instead of re-encoding all shader bindings in encode_args_slow.
static __attribute__((noinline)) int encode_args_patch_hu(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, int render_binding) {
    sh_hu_snap *sp = sh->ab_hu_snap;
    if (sh->ab_hu_ok != 1 || !sp || !sp->valid || sp->stage != (uint8_t)nvn_stage) return 0;
    if (g_sbw_over || g_pend_over || g_res_check_on || !sh->ab_hu_mask) return 0;
    uint64_t pgen = pool_gen_cur();
    if (sh->ab_hu_dgen != g_hu_gen || sh->ab_hu_pgen != pgen) return 0;
    if (sp->tb2_gen != atomic_load_explicit(&g_tb2_retire_gen, memory_order_relaxed)) return 0;
    if ((unsigned)nvn_stage < 5 && (g_fb_stages >> nvn_stage & 1u) && g_fb_n) return 0;
    if (sh->rf.border && (atomic_load_explicit(&g_border_any, memory_order_relaxed) || border_keep_on())) return 0;
    if (__builtin_expect(!sh->ab_np, 0)) ab_ix_build(sh);
    uint64_t kept_ugen = sh->ab_ugen;
    int binst_dirty = nvn_stage != 5 && sh->rf.drv_read[0] && sh->ab_binst != g_draw_binst;
    int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                        (kept_ugen != g_args_ugen[5] || sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
    if ((binst_dirty && (sh->mesh_kind || sh->ab_drv0_aid == 0xff)) ||
        (cs_drv0_dirty && (g_dispatch_ind || sh->ab_drv0_aid == 0xff))) return 0;
    const uint8_t *base[16]; uint64_t sz[16];
    for (unsigned m = sh->ab_hu_mask; m; m &= m - 1) {
        int r = __builtin_ctz(m);
        base[r] = ubo_rc_base(nvn_stage, r, &sz[r]);
        if (!base[r]) return 0;
    }
    enum { HU_PATCH_MAX = 64 };
    uint8_t chg_k[HU_PATCH_MAX];
    uint64_t chg_w[HU_PATCH_MAX], chg_val[HU_PATCH_MAX], sbuf_blen[HU_PATCH_MAX], sbuf_mo[HU_PATCH_MAX];
    int nchg = 0, need_rmu = 0, any_texu = 0, any_sbufu = 0;
    const nvn_rbind *rb = sh->rf.b;
    for (int k = 0; k < sp->n; k++) {
        const nvn_rbind *b = &rb[sp->bix[k]];
        uint64_t w = 0;
        if (!hu_bind_word(b, base, sz, &w)) return 0;
        if (w == sp->val[k]) continue;
        if (b->kind == NVN_RB_TEXU) {
            if (b->dtt == (uint8_t)MTLTextureTypeTextureBuffer || b->tbx) return 0;
            any_texu = 1; need_rmu = 1;
        } else if (b->kind == NVN_RB_SAMPU) {
            if (!b->bw) need_rmu = 1;
        } else if (b->kind == NVN_RB_SBUFU) {
            if (b->rw) return 0;
            any_sbufu = 1;
        } else {
            return 0;
        }
        if (nchg >= HU_PATCH_MAX) return 0;
        chg_k[nchg] = (uint8_t)k; chg_w[nchg] = w; nchg++;
    }
    int has_rect = atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed);
    if (any_texu && (has_rect || atomic_load_explicit(&g_has_aniso_lone, memory_order_relaxed))) return 0;
    int need_sblen = any_sbufu && sh->rf.sblen && !sh->ab_sblen_skipped;
    if (need_sblen && (!sh->ab_sblen_cpu || sh->ab_sblen_epoch != g_arena_epoch || sh->ab_sblen_aid == 0xff)) return 0;
    if (any_sbufu) {
        int can_vbp = pc_tp() == g_pc_rep_tp;
        for (int c = 0; c < nchg; c++) {
            const nvn_rbind *b = &rb[sp->bix[chg_k[c]]];
            if (b->kind != NVN_RB_SBUFU) continue;
            uint64_t addr = ucb_handle_addr(chg_w[c]);
            void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int whole_ord = 0, hit = 0;
            if (addr && can_vbp) {
                const pc_ent *vc = vbp_lookup_ref(pgen, addr, MTL_LEN_UNKNOWN, &gpu);
                if (vc) { mb = (__bridge void *)vc->buf; mo = addr - vc->base; blen = vc->blen; whole_ord = vc->whole_ord; hit = 1; }
            }
            if (addr && !hit) {
                hit = mtl_lookup_why_ex(addr, MTL_LEN_UNKNOWN, "SBUFU", &mb, &mo, &gpu, &blen, &whole_ord);
                if (hit && can_vbp) { const pc_ent *pe = pc_get(addr, MTL_LEN_UNKNOWN); if (pe && pe->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(pgen, addr, pe); }
            }
            sb_note_addr(sh, b, addr, hit, whole_ord);
            if (sh->rf.sblen && sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) return 0;
            if (hit) { chg_val[c] = gpu; sbuf_blen[c] = blen; sbuf_mo[c] = mo; }
            else { chg_val[c] = dummy_buf_gpu(); sbuf_blen[c] = 0; sbuf_mo[c] = 0; }
        }
    }
    if (need_rmu) {
        os_unfair_lock_lock(&g_rmu);
        for (int c = 0; c < nchg; c++) {
            const nvn_rbind *b = &rb[sp->bix[chg_k[c]]];
            if (b->kind == NVN_RB_TEXU) {
                uint32_t h = (uint32_t)chg_w[c];
                if (b->soff) { uint32_t o = (uint32_t)(chg_w[c] >> 32); h |= b->raw_id ? o << 20 : o; }
                int tid = ubo_tex_id(h);
                void *tv = NULL; uint8_t vtt = 0; uint32_t vpf = 0;
                uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, &vpf) : 0;
                if (tv) {
                    __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
                    if (!treg_fam_valid(tid, t) || vtt == (uint8_t)MTLTextureTypeTextureBuffer) {
                        os_unfair_lock_unlock(&g_rmu);
                        return 0;
                    }
                    if (vtt != b->dtt) {
                        uint64_t r2 = 0; id<MTLTexture> v = tex_fit(tid, t, (MTLTextureType)b->dtt, b->dpf, &r2);
                        if (v) { t = v; trid = r2; vtt = (uint8_t)v.textureType; vpf = (uint32_t)v.pixelFormat; }
                        else tex_mis_note(sh, nvn_stage, -1, tid, t, (MTLTextureType)b->dtt, "bound as is");
                    }
                    if (b->dpf == NVN_DPF_FLOAT && mtl_pf_dpf((MTLPixelFormat)vpf) != NVN_DPF_FLOAT) {
                        uint64_t r2 = 0; id<MTLTexture> v = tex_float_fit(tid, t, &r2);
                        if (v) { t = v; trid = r2; }
                    }
                    chg_val[c] = trid;
                } else {
                    chg_val[c] = g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3];
                }
            } else if (b->kind == NVN_RB_SAMPU) {
                if (b->bw) { chg_val[c] = dummy_samp_rid(); continue; }
                int sid;
                if (b->raw_id) {
                    uint32_t sw = (uint32_t)chg_w[c];
                    if (b->soff) sw |= (uint32_t)(chg_w[c] >> 32) >> 20;
                    sid = sw ? ubo_samp_id(sw << 20) : SAMP_POOL_ZERO;
                } else {
                    uint32_t h = (uint32_t)chg_w[c];
                    if (b->soff) h |= (uint32_t)(chg_w[c] >> 32);
                    sid = ubo_samp_id(h);
                }
                __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
                uint64_t srid = ss ? samp_rid(sid) : dummy_samp_rid();
                if (ss && (has_rect || (sid > 0 && g_srid_g[sid]))) {
                    int tid = samp_tex_id(sh, nvn_stage, b);
                    if (tid >= 0 && treg_is_rect(tid)) { os_unfair_lock_unlock(&g_rmu); return 0; }
                    if (tid >= 0 && sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) { srid = g_srid_g[sid]; aniso_lone_log(sh, nvn_stage, sid); }
                }
                chg_val[c] = srid;
            }
        }
        os_unfair_lock_unlock(&g_rmu);
        if (__builtin_expect(render_binding && (id)g_enc != en, 0)) return -1;
    }
    int ix_ok = sh->ab_np != 0xff;
    int cbs_dirty = !ix_ok || (sh->ab_has_cbsize && (sh->ab_cbs_gen != g_cbsize_gen[nvn_stage] || sh->ab_cbs_epoch != g_arena_epoch));
    unsigned dirty_cb = ~0u;
    if (__builtin_expect(ix_ok && !sh->ab_cb_other, 1)) {
        dirty_cb = 0;
        for (unsigned m = sh->ab_cb_mask; m; m &= m - 1) {
            int r = __builtin_ctz(m);
            if (g_ubo_sgen[nvn_stage][r] > kept_ugen) dirty_cb |= 1u << r;
        }
    }
    NSUInteger arg_len = shader_arg_len(sh);
    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(arg_len, &ab); size_t off = at.off;
    uint64_t ab_gpu = at.gpu;
    uint64_t *p = (uint64_t *)(void *)at.cpu;
    memcpy(p, sh->ab_cpu, arg_len);
    uint32_t *sblen = NULL;
    if (need_sblen) {
        __unsafe_unretained id<MTLBuffer> sb; arena_at sat = arena_take_u(DMSH_SBLEN_BYTES, &sb); (void)sb;
        sblen = (uint32_t *)(void *)sat.cpu; memcpy(sblen, sh->ab_sblen_cpu, DMSH_SBLEN_BYTES);
        p[sh->ab_sblen_aid] = sat.gpu;
        za_check(sat.gpu, "argument block address slot", sh->ab_sblen_aid);
    }
    for (int c = 0; c < nchg; c++) {
        const nvn_rbind *b = &rb[sp->bix[chg_k[c]]];
        if (b->kind == NVN_RB_SAMPU && b->bw) { sp->val[chg_k[c]] = chg_w[c]; continue; }
        p[b->aid] = chg_val[c];
        if (b->kind == NVN_RB_SBUFU) {
            za_check(chg_val[c], "argument block address slot", b->aid);
            if (sblen) sblen_put_len(sblen, b, sbuf_blen[c], sbuf_mo[c]);
        }
        sp->val[chg_k[c]] = chg_w[c];
    }
    encode_args_patch_cb_slots(p, sh, nvn_stage, kept_ugen, dirty_cb, cbs_dirty, ix_ok);
    if (__builtin_expect(binst_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db; uint8_t *dcpu = NULL;
        uint64_t dgpu = drv0_buf_u(nvn_stage, &db, &dcpu);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_drv0_cpu = dcpu; sh->ab_drv0_epoch = g_arena_epoch; sh->ab_binst = g_draw_binst;
    } else if (__builtin_expect(cs_drv0_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db;
        uint64_t dgpu = drv0_cs_buf_u(&db);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_asgen = g_as_gen[5]; memcpy(sh->ab_cs_dim, g_dispatch_dim, 12);
    }
    if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
    bind_args(en, nvn_stage, metal_vertex, ab, ab_gpu, off, sh->rf.abi);
    sh->ab_buf = ab; sh->ab_cpu = at.cpu; sh->ab_gpu = ab_gpu; sh->ab_off = off; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_cbgen = g_cbgen;
    sh->ab_ugen = g_args_ugen[nvn_stage]; sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch;
    if (sblen) { sh->ab_sblen_cpu = sblen; sh->ab_sblen_epoch = g_arena_epoch; }
    if (nchg) { sp->id = ++g_hu_snap_id; sp->first_ugen = g_args_ugen[nvn_stage]; }
    sp->match_ugen = 0; sp->match_res = 0;
    g_args_wrote[nvn_stage] = g_args_seq;
    g_stat_args_patch++;
    return 1;
}
static __attribute__((noinline)) int encode_args_patch_cb(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, int render_binding) {
    if (__builtin_expect((unsigned)nvn_stage >= NVN_RESOURCE_STAGES, 0)) return 0;
    uint64_t kept_ugen = sh->ab_ugen;
    if (!args_hu_clean(sh, nvn_stage, kept_ugen)) return encode_args_patch_hu(en, sh, nvn_stage, metal_vertex, render_binding);
    if (__builtin_expect(!sh->ab_np, 0)) ab_ix_build(sh);
    int binst_dirty = nvn_stage != 5 && sh->rf.drv_read[0] && sh->ab_binst != g_draw_binst;
    int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                        (kept_ugen != g_args_ugen[5] || sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
    if ((binst_dirty && (sh->mesh_kind || sh->ab_drv0_aid == 0xff)) ||
        (cs_drv0_dirty && (g_dispatch_ind || sh->ab_drv0_aid == 0xff))) return 0;
    int ix_ok = sh->ab_np != 0xff;
    int cbs_dirty = !ix_ok || (sh->ab_has_cbsize && (sh->ab_cbs_gen != g_cbsize_gen[nvn_stage] || sh->ab_cbs_epoch != g_arena_epoch));
    unsigned dirty_cb = ~0u;
    if (__builtin_expect(ix_ok && !sh->ab_cb_other, 1)) {
        dirty_cb = 0;
        for (unsigned m = sh->ab_cb_mask; m; m &= m - 1) {
            int r = __builtin_ctz(m);
            if (g_ubo_sgen[nvn_stage][r] > kept_ugen) dirty_cb |= 1u << r;
        }
        if (!dirty_cb && !cbs_dirty && !binst_dirty && !cs_drv0_dirty) {
            if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
            bind_args(en, nvn_stage, metal_vertex, sh->ab_buf, sh->ab_gpu, sh->ab_off, sh->rf.abi);
            sh->ab_ugen = g_args_ugen[nvn_stage];
            g_stat_args_reuse++;
            return 1;
        }
    }
    NSUInteger arg_len = shader_arg_len(sh);
    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(arg_len, &ab); size_t off = at.off;
    uint64_t ab_gpu = at.gpu;   // cbuf_slot_u / cbsize_table_u below allocate too (arena_take_u)
    uint64_t *p = (uint64_t *)(void *)at.cpu;
    memcpy(p, sh->ab_cpu, arg_len);
    encode_args_patch_cb_slots(p, sh, nvn_stage, kept_ugen, dirty_cb, cbs_dirty, ix_ok);
    if (__builtin_expect(binst_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db; uint8_t *dcpu = NULL;
        uint64_t dgpu = drv0_buf_u(nvn_stage, &db, &dcpu);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_drv0_cpu = dcpu; sh->ab_drv0_epoch = g_arena_epoch; sh->ab_binst = g_draw_binst;
    } else if (__builtin_expect(cs_drv0_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db;
        uint64_t dgpu = drv0_cs_buf_u(&db);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_asgen = g_as_gen[5]; memcpy(sh->ab_cs_dim, g_dispatch_dim, 12);
    }
    if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
    bind_args(en, nvn_stage, metal_vertex, ab, ab_gpu, off, sh->rf.abi);
    sh->ab_buf = ab; sh->ab_cpu = at.cpu; sh->ab_gpu = ab_gpu; sh->ab_off = off; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_cbgen = g_cbgen; sh->ab_ugen = g_args_ugen[nvn_stage]; sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch; g_args_wrote[nvn_stage] = g_args_seq;   // pass, base instance, pool and binding generations are the ones the copied block was encoded for
    g_stat_args_patch++;
    return 1;
}
static __attribute__((noinline)) int encode_args_patch_pool(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, int render_binding) {
    if (__builtin_expect((unsigned)nvn_stage >= NVN_RESOURCE_STAGES, 0)) return 0;
    if (nvn_stage == 1 && g_fb_pool_seq == g_draw_seq) return 0;
    uint64_t kept_ugen = sh->ab_ugen;
    if (!args_hu_clean(sh, nvn_stage, kept_ugen)) return 0;
    const nvn_rbind *rb = sh->rf.b;
    const uint64_t *old_slots = (const uint64_t *)(const void *)sh->ab_cpu;
    uint64_t pool_val[8];
    uint32_t pool_chg = 0;
    int np = sh->ab_pool_n;
    os_unfair_lock_lock(&g_rmu);
    for (int j = 0; j < np; j++) {
        const nvn_rbind *b = &rb[sh->ab_pool_ix[j]];
        __unsafe_unretained id<MTLBuffer> pb = nil;
        uint64_t addr = b->kind == NVN_RB_SAMPP ? pool_gpu(1, 0, 0, S.samp_base, &pb) : pool_gpu(0, b->dtt, b->dpf, S.tex_base, &pb);
        pool_val[j] = addr;
        if (addr != old_slots[b->aid]) pool_chg |= 1u << j;
    }
    uint64_t new_pgen = g_psnap_gen;
    os_unfair_lock_unlock(&g_rmu);
    if (__builtin_expect(render_binding && (id)g_enc != en, 0)) return -1;
    if (!pool_chg) {
        sh->ab_pgen = new_pgen;
        int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                            (sh->ab_ugen != g_args_ugen[5] || sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
        if (sh->ab_ugen == g_args_ugen[nvn_stage] && !cs_drv0_dirty) {
            if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
            bind_args(en, nvn_stage, metal_vertex, sh->ab_buf, sh->ab_gpu, sh->ab_off, sh->rf.abi);
            g_stat_args_reuse++;
            return 1;
        }
        return encode_args_patch_cb(en, sh, nvn_stage, metal_vertex, render_binding);
    }
    if (__builtin_expect(!sh->ab_np, 0)) ab_ix_build(sh);
    int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                        (sh->ab_ugen != g_args_ugen[5] || sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
    if (cs_drv0_dirty && (g_dispatch_ind || sh->ab_drv0_aid == 0xff)) return 0;
    int ix_ok = sh->ab_np != 0xff;
    int ubo_moved = sh->ab_ugen != g_args_ugen[nvn_stage];
    int cbs_dirty = ubo_moved && (!ix_ok || (sh->ab_has_cbsize && (sh->ab_cbs_gen != g_cbsize_gen[nvn_stage] || sh->ab_cbs_epoch != g_arena_epoch)));
    unsigned dirty_cb = 0;
    if (ubo_moved) {
        if (__builtin_expect(ix_ok && !sh->ab_cb_other, 1)) {
            for (unsigned m = sh->ab_cb_mask; m; m &= m - 1) {
                int r = __builtin_ctz(m);
                if (g_ubo_sgen[nvn_stage][r] > kept_ugen) dirty_cb |= 1u << r;
            }
        } else dirty_cb = ~0u;
    }
    NSUInteger arg_len = shader_arg_len(sh);
    __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(arg_len, &ab); size_t off = at.off;
    uint64_t ab_gpu = at.gpu;
    uint64_t *p = (uint64_t *)(void *)at.cpu;
    memcpy(p, sh->ab_cpu, arg_len);
    for (uint32_t m = pool_chg; m; m &= m - 1) {
        int j = __builtin_ctz(m);
        const nvn_rbind *b = &rb[sh->ab_pool_ix[j]];
        p[b->aid] = pool_val[j];
        za_check(pool_val[j], "argument block address slot", b->aid);
    }
    encode_args_patch_cb_slots(p, sh, nvn_stage, kept_ugen, dirty_cb, cbs_dirty, ix_ok);
    if (__builtin_expect(cs_drv0_dirty, 0)) {
        __unsafe_unretained id<MTLBuffer> db;
        uint64_t dgpu = drv0_cs_buf_u(&db);
        p[sh->ab_drv0_aid] = dgpu;
        za_check(dgpu, "argument block address slot", sh->ab_drv0_aid);
        sh->ab_asgen = g_as_gen[5]; memcpy(sh->ab_cs_dim, g_dispatch_dim, 12);
    }
    if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
    bind_args(en, nvn_stage, metal_vertex, ab, ab_gpu, off, sh->rf.abi);
    sh->ab_buf = ab; sh->ab_cpu = at.cpu; sh->ab_gpu = ab_gpu; sh->ab_off = off; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_cbgen = g_cbgen;
    sh->ab_pgen = new_pgen;
    sh->ab_ugen = g_args_ugen[nvn_stage]; sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch;
    g_args_wrote[nvn_stage] = g_args_seq;
    g_stat_args_patch++;
    return 1;
}
static inline int ab_mtk_c0_ok(__unsafe_unretained NvShader *sh, int nvn_stage) {
    if (!(sh->rf.drv_read[0] && (nvn_stage == 3 || nvn_stage == 4) && sh->mesh_kind && dm_sdk_ounce())) return 1;
    if (sh->mesh_kind == 2 && g_mtk_c0_cpu) return sh->ab_mtk_c0_gpu == g_mtk_c0_gpu && g_mtk_c0_gpu != 0;
    return !sh->ab_mtk_c0_gpu && memcmp(sh->ab_mtk_dim, g_mtk_dim, sizeof sh->ab_mtk_dim) == 0;
}
static inline __attribute__((always_inline)) int encode_args(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex) {
    cbs_note(sh); za_shader((__bridge const void *)sh, sh->key[0] ? sh->key : sh->builtin ? sh->builtin : "?"); AP_B;
    int r;
    if (__builtin_expect((unsigned)nvn_stage < NVN_RESOURCE_STAGES && nvn_stage != NVN_RT_RESOURCE_STAGE && !sh->rf.ngptr && !passdump() && !g_ks_watch, 1)) {
        if (__builtin_expect(!sh->rf.nb, 0)) { r = 1; goto out; }
        args_sync_dirty();
        if (__builtin_expect(ab_block_live(sh, nvn_stage)
            && (!sh->ab_sbuf_epoch || sh->ab_sbuf_epoch == g_sbuf_epoch) && ab_mtk_c0_ok(sh, nvn_stage), 1)) {
            int binst_dirty = nvn_stage != 5 && sh->rf.drv_read[0] && sh->ab_binst != g_draw_binst;
            int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                                (sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
            int pgen_dirty = (sh->rf.pool || sh->rf.htab) && sh->ab_pgen != g_psnap_gen;
            int push_dirty = args_uses_push(sh) && sh->ab_push_gen != g_push_gen[nvn_stage == 5];
            int bind_clean = sh->ab_bind_gen == g_args_bind_gen[nvn_stage];
            if (__builtin_expect(!push_dirty && bind_clean, 1)) {
                if (__builtin_expect(!pgen_dirty, 1)) {
                    if (!binst_dirty && !cs_drv0_dirty && sh->ab_ugen == g_args_ugen[nvn_stage]) {
                        if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
                        bind_args(en, nvn_stage, metal_vertex, sh->ab_buf, sh->ab_gpu, sh->ab_off, sh->rf.abi);
                        g_stat_args_reuse++;
                        r = 1;
                        goto out;
                    }
                    if (__builtin_expect(!g_args_geo_only && args_cbuf_only(sh), 1)) {
                        int cr = encode_args_patch_cb(en, sh, nvn_stage, metal_vertex, en && (id)g_enc == en);
                        if (cr != 0) { r = cr > 0 ? 1 : 0; goto out; }
                        NSUInteger arg_len = shader_arg_len(sh);
                        r = encode_args_slow(en, sh, nvn_stage, metal_vertex, NULL, arg_len, en && (id)g_enc == en);
                        goto out;
                    }
                } else if (!binst_dirty && !g_args_geo_only && args_cbuf_only(sh) && args_pool_patchable(sh)) {
                    int pr = encode_args_patch_pool(en, sh, nvn_stage, metal_vertex, en && (id)g_enc == en);
                    if (pr != 0) { r = pr > 0 ? 1 : 0; goto out; }
                    NSUInteger arg_len = shader_arg_len(sh);
                    r = encode_args_slow(en, sh, nvn_stage, metal_vertex, NULL, arg_len, en && (id)g_enc == en);
                    goto out;
                }
            } else if (push_dirty && bind_clean && !pgen_dirty && !g_args_geo_only && args_push_patchable(sh)) {
                if (encode_args_patch_push(en, sh, nvn_stage, metal_vertex)) { r = 1; goto out; }
                NSUInteger arg_len = shader_arg_len(sh);
                r = encode_args_slow(en, sh, nvn_stage, metal_vertex, NULL, arg_len, en && (id)g_enc == en);
                goto out;
            } else if (!push_dirty && !pgen_dirty && !g_args_geo_only && sh->ab_other_gen == g_args_other_gen[nvn_stage] && args_slot_patchable(sh)) {
                int sp = encode_args_patch_slots(en, sh, nvn_stage, metal_vertex, en && (id)g_enc == en);
                if (sp != 0) { r = sp > 0 ? 1 : 0; goto out; }
                NSUInteger arg_len = shader_arg_len(sh);
                r = encode_args_slow(en, sh, nvn_stage, metal_vertex, NULL, arg_len, en && (id)g_enc == en);
                goto out;
            }
        }
    }
    r = encode_args_full(en, sh, nvn_stage, metal_vertex, NULL);
out:
    AP_E(3);
    return r;
}
static int encode_args_full(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, const rt_argument_values *rt) {
    if ((unsigned)nvn_stage >= NVN_RESOURCE_STAGES) MDIE("argument encoding has unsupported resource stage %d", nvn_stage);
    if (!sh->rf.nb) return 1;
    int render_binding = en && (id)g_enc == en;
    if (sh->rf.ngptr) gmem_discover(sh, nvn_stage);
    args_sync_dirty();
    int cs_drv0_dirty = nvn_stage == 5 && sh->rf.drv_read[0] &&
                        (sh->ab_asgen != g_as_gen[5] || memcmp(sh->ab_cs_dim, g_dispatch_dim, 12) != 0);
    int live_nopush = !passdump() && !g_ks_watch && ab_block_live(sh, nvn_stage) && nvn_stage != NVN_RT_RESOURCE_STAGE && !(nvn_stage != 5 && sh->rf.drv_read[0] && sh->ab_binst != g_draw_binst) && ab_mtk_c0_ok(sh, nvn_stage) && (!sh->ab_sbuf_epoch || sh->ab_sbuf_epoch == g_sbuf_epoch);
    int push_dirty = args_uses_push(sh) && sh->ab_push_gen != g_push_gen[nvn_stage == 5];
    int live = live_nopush && !push_dirty;
    int base_ok = live && sh->ab_bind_gen == g_args_bind_gen[nvn_stage];
    int pgen_dirty = (sh->rf.pool || sh->rf.htab) && sh->ab_pgen != g_psnap_gen;
    int reusable = base_ok && !pgen_dirty;
    if (reusable && !cs_drv0_dirty && sh->ab_ugen == g_args_ugen[nvn_stage]) {
        if (__builtin_expect(ab_has_rw_replay(sh), 0)) ab_note_sbufu_rw(sh);
        bind_args(en, nvn_stage, metal_vertex, sh->ab_buf, sh->ab_gpu, sh->ab_off, sh->rf.abi);
        g_stat_args_reuse++;
        return 1;
    }
    if (live_nopush && push_dirty && sh->ab_bind_gen == g_args_bind_gen[nvn_stage] && !pgen_dirty && !g_args_geo_only && args_push_patchable(sh)) {
        if (encode_args_patch_push(en, sh, nvn_stage, metal_vertex)) return 1;
    }
    NSUInteger arg_len = shader_arg_len(sh);
    // A mesh draw's geometry stage (geo_mesh_encode): the run's previous draw left this shader's block and only g_geo_bind / UBO / SSBO changed: copy and patch those slots.
    if (g_args_geo_only && !sh->ab_sbuf_epoch && (!sh->rf.sblen || sh->ab_sbuf_gen == g_args_sparse_seen) && !g_res_check_on && sh->ab_buf && !passdump() && !g_ks_watch && sh->ab_pass == g_pass.serial && !(sh->rf.drv_read[0] && sh->ab_binst != g_draw_binst) && ab_mtk_c0_ok(sh, nvn_stage) && !((sh->rf.pool || sh->rf.htab) && sh->ab_pgen != g_psnap_gen)) {
        __unsafe_unretained id<MTLBuffer> ab; arena_at at = arena_take_u(arg_len, &ab); size_t off = at.off; uint64_t ab_gpu = at.gpu; uint64_t *p = (uint64_t *)(void *)at.cpu;
        memcpy(p, sh->ab_cpu, arg_len);
        uint64_t kept_ugen = sh->ab_ugen, kept_gen = sh->ab_gen;
        uint64_t pgen = pool_gen_cur();
        int cbs_dirty = sh->ab_cbs_gen != g_cbsize_gen[nvn_stage] || sh->ab_cbs_epoch != g_arena_epoch;
        if (!sh->ab_gnp) ab_gix_build(sh);
        uint32_t *sblen = NULL;
        int cnt = sh->ab_gnp != 0xff ? sh->ab_gnp - 1 : sh->rf.nb;
        const uint8_t *ix = sh->ab_gnp != 0xff ? sh->ab_gix : NULL;
        for (int j = 0; j < cnt; j++) { const nvn_rbind *b = &sh->rf.b[ix ? ix[j] : j]; __unsafe_unretained id<MTLBuffer> use;
            if (b->kind == NVN_RB_CBUF) { if (b->reg < 16 && g_ubo_sgen[nvn_stage][b->reg] <= kept_ugen) continue;
                p[b->aid] = cbuf_slot_u(sh, nvn_stage, b, pgen, &use); }
            else if (b->kind == NVN_RB_CBSIZE) { if (cbs_dirty) p[b->aid] = cbsize_table_u(nvn_stage, &use); else continue; }
            else if (b->kind == NVN_RB_GEOMETRY) p[b->aid] = g_geo_bind[b->reg];
            else if (b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_UBOP) {
                int reg = b->reg;
                int is_rw = b->rw && b->kind == NVN_RB_SBUFP && !(reg < 32 && (sh->sb_ro >> reg & 1));
                if (b->kind == NVN_RB_UBOP && reg < 16 && g_ubo_sgen[nvn_stage][reg] <= kept_ugen) continue;
                if (b->kind == NVN_RB_SBUFP && !is_rw && reg < 16 && g_ssbo_sgen[nvn_stage][reg] <= kept_gen) continue;
                if (sh->rf.sblen && !sh->ab_sblen_skipped && sh->ab_sblen_cpu && b->sbx && !sblen) {
                    __unsafe_unretained id<MTLBuffer> sb; arena_at sat = arena_take_u(DMSH_SBLEN_BYTES, &sb); (void)sb;
                    sblen = (uint32_t *)(void *)sat.cpu; memcpy(sblen, sh->ab_sblen_cpu, DMSH_SBLEN_BYTES);
                    p[sh->ab_sblen_aid] = sat.gpu; za_check(sat.gpu, "argument block address slot", sh->ab_sblen_aid);
                }
                const p_bind_buf *u = reg < 16 ? (b->kind == NVN_RB_UBOP ? &S.ubo[nvn_stage][reg] : &S.ssbo[nvn_stage][reg]) : NULL; void *mb; uint64_t mo = 0, gpu = 0;
                static struct { uint64_t gen; pc_ent pc; } g_sbm[NVN_RESOURCE_STAGES][16];
                if (u && u->addr && (u->size || b->kind == NVN_RB_SBUFP)) {
                    uint64_t sz = u->size ? u->size : MTL_LEN_UNKNOWN, wlen = 0, blen = 0; int ok = 0;
                    int sm = b->kind == NVN_RB_SBUFP && u->size && reg < 16 && pc_tp() == g_pc_rep_tp;
                    if (sm && g_sbm[nvn_stage][reg].gen == pgen && u->addr >= g_sbm[nvn_stage][reg].pc.lo && u->addr < g_sbm[nvn_stage][reg].pc.hi && sz <= UINT64_MAX - u->addr && pc_holds(&g_sbm[nvn_stage][reg].pc, u->addr, sz)) {
                        mo = u->addr - g_sbm[nvn_stage][reg].pc.base; gpu = g_sbm[nvn_stage][reg].pc.gpu + mo; blen = g_sbm[nvn_stage][reg].pc.blen;
                        wlen = u->size;
                        ok = 1;
                    } else if (sm) {
                        const pc_ent *vc = vbp_lookup_ref(pgen, u->addr, sz, &gpu);
                        if (vc) {
                            mo = u->addr - vc->base; blen = vc->blen; wlen = u->size; ok = 1;
                        }
                    }
                    if (!ok) {
                        if (u->size ? mtl_gpu_addr_len(u->addr, sz, &mb, &mo, &gpu, &blen) : mtl_gpu_addr_len_why(u->addr, MTL_LEN_UNKNOWN, &mb, &mo, &gpu, &blen, "SBUFP size=0")) {
                            if (sm) { const pc_ent *c = pc_get(u->addr, sz); if (c && c->buf == (__bridge id<MTLBuffer>)mb) { g_sbm[nvn_stage][reg].gen = pgen; g_sbm[nvn_stage][reg].pc = *c; vbp_insert_addr(pgen, u->addr, c); } else g_sbm[nvn_stage][reg].pc.hi = 0; }
                            wlen = sbw_len(u->size, mb, mo); ok = 1;
                        } else if (u->size > 1) {
                            uint64_t plo = 0, phi = 0;
                            uint64_t clamped = mtl_pool_span(u->addr, &plo, &phi) && phi > u->addr && u->size > phi - u->addr ? phi - u->addr : 1;
                            if (mtl_gpu_addr_len(u->addr, clamped, &mb, &mo, &gpu, &blen) || (clamped > 1 && mtl_gpu_addr_len(u->addr, 1, &mb, &mo, &gpu, &blen))) {
                                wlen = sbw_len(u->size, mb, mo); ok = 1;
                            }
                        }
                    }
                    uint64_t room = blen > mo ? blen - mo : 0;
                    sb_note(sh, b, u, ok ? room : 0);
                    if ((sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) || (u->size && sbuf_sparse(sblen, b, u->addr, u->size, room)))
                        return encode_args_slow(en, sh, nvn_stage, metal_vertex, rt, arg_len, render_binding);
                    if (ok) {
                        p[b->aid] = gpu;
                        if (sblen && b->sbx) sblen_put_len(sblen, b, blen, mo);
                        if (is_rw) sbw_note(u->addr, MIN(wlen, room), SBW_GPU);
                    } else { p[b->aid] = dummy_buf_gpu(); if (sblen && b->sbx) sblen_put_len(sblen, b, 0, 0); }
                } else { p[b->aid] = dummy_buf_gpu(); if (sblen && b->sbx) sblen_put_len(sblen, b, 0, 0); sb_note(sh, b, u, 0); if (sh->ab_sblen_skipped && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0) return encode_args_slow(en, sh, nvn_stage, metal_vertex, rt, arg_len, render_binding); }
            }
            else continue;
            if (g_args_mesh && nvn_stage == 2 && b->kind == NVN_RB_GEOMETRY && (b->reg < 3 || b->reg == 4)) continue;   // mesh-local scratch, as args_check_addresses skips it
            za_check(p[b->aid], "argument block address slot", b->aid); }
        bind_args(en, nvn_stage, metal_vertex, ab, ab_gpu, off, sh->rf.abi);
        sh->ab_buf = ab; sh->ab_cpu = at.cpu; sh->ab_gpu = ab_gpu; sh->ab_off = off; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_ugen = g_args_ugen[nvn_stage]; sh->ab_gen = g_args_gen[nvn_stage]; sh->ab_bind_gen = g_args_bind_gen[nvn_stage]; sh->ab_sbgen = g_ssbo_gen[nvn_stage]; sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch;
        if (sblen) { sh->ab_sblen_cpu = sblen; sh->ab_sblen_epoch = g_arena_epoch; }
        g_args_wrote[nvn_stage] = g_args_seq;
        g_stat_args_patch++;
        return 1;
    }
    if (base_ok && pgen_dirty && !g_args_geo_only && args_cbuf_only(sh) && args_pool_patchable(sh)) {
        int pr = encode_args_patch_pool(en, sh, nvn_stage, metal_vertex, render_binding);
        if (pr != 0) return pr > 0 ? 1 : 0;
    }
    if (reusable && args_cbuf_only(sh)) {
        int cr = encode_args_patch_cb(en, sh, nvn_stage, metal_vertex, render_binding);
        if (cr != 0) return cr > 0 ? 1 : 0;
    }
    if (live && !base_ok && !pgen_dirty && !g_args_geo_only && sh->ab_other_gen == g_args_other_gen[nvn_stage] && args_slot_patchable(sh)) {
        int sp = encode_args_patch_slots(en, sh, nvn_stage, metal_vertex, render_binding);
        if (sp != 0) return sp > 0 ? 1 : 0;
    }
    return encode_args_slow(en, sh, nvn_stage, metal_vertex, rt, arg_len, render_binding);
}
// The shader selects the array index. Name each possible source even when B rows are limited to the first encode.
static __attribute__((noinline, cold)) void passdump_tex_array(int stage, const char *kind, int k, int tid, int real, int bl) {
    if (tid < 0) return;
    uint64_t ser = real && tid < g_ntreg ? g_treg[tid].t.serial : 0;
    if (ser) PD("R %llu st%d %s [%d] ser=%llu", g_stat_pass, stage, kind, k, ser);
    if (bl) PD("B %llu st%d %s [%d] tid=%d %s ser=%llu", g_stat_pass, stage, kind, k, tid, real ? "real" : "dummy", ser);
}
static __attribute__((noinline)) int encode_args_slow(__unsafe_unretained id<MTLCommandEncoder> en, __unsafe_unretained NvShader *sh, int nvn_stage, int metal_vertex, const rt_argument_values *rt, NSUInteger arg_len, int render_binding) {
    int gmem_aid = -1; id<MTLBuffer> raw_map = nil; int gml_taken = 0;   // the slot that holds the raw pool table (gmem_slot_note), and the table this block's log and table slot share
    // Fill the validated Metal layout in its submission arena, as on the patch paths. Two c2 texture/sampler pairs alone take 1,204 entries.
    __unsafe_unretained id<MTLBuffer> ab; arena_at block = arena_take_u(arg_len, &ab);
    uint64_t *slots = (uint64_t *)(void *)block.cpu; memset(slots, 0, arg_len);
    #define USE(r, u) do { (void)(u); if (__builtin_expect(g_res_check_on, 0)) res_check((r), sh->key, reg); } while (0)
    // DM_NVN_PASSDUMP: on the first new encode per pass per stage, records the shader key (K) and the actual source of each binding (B: UBO address / length / first 4 floats, texture ID and serial, or "dummy")
    static uint64_t bl_pass[NVN_RESOURCE_STAGES]; static int bl_all = -1; if (bl_all < 0) bl_all = getenv("DM_NVN_PASSDUMP_ALL") != NULL;   // Record on every new encode (otherwise only the first time per pass per stage)
    int dump = passdump();
    int bl = dump && (bl_all || g_kd_force || bl_pass[nvn_stage] != g_stat_pass);
    if (bl) { bl_pass[nvn_stage] = g_stat_pass; PD("K %llu st%d key=%s nb=%d", g_stat_pass, nvn_stage, sh->key[0] ? sh->key : sh->builtin ? sh->builtin : "?", sh->rf.nb); }
    uint32_t bmask = 0; float bk[DMSH_BORDER_SAMPLERS][4];   // the border colour block (see nvn_border.h): the twins that correct, their factors
    // The offset table (dmsh_abi.h DMSH_TBIAS_BANK), as long as the shader declares it: each buffer image's and buffer texture's element offset (tbuf_lead), an array's one per element;
    // 0 for an aligned texture, an unbound slot or a texture of another kind
    uint32_t *tbias = NULL; uint64_t tbias_gpu = 0; __unsafe_unretained id<MTLBuffer> tbias_buf = nil;
    if (sh->rf.tbias_n) { arena_at at = arena_take_u(sh->rf.tbias_n * 4u, &tbias_buf); tbias = (uint32_t *)(void *)at.cpu; tbias_gpu = at.gpu; memset(tbias, 0, sh->rf.tbias_n * 4u); }
    // The length table of the bounded storage buffers (dmsh_abi.h DMSH_SBLEN_BANK, sblen_put), filled as they are encoded; 0 for a slot with no buffer, which reads nothing.
    // When dm_sb_fits compiled out all length-table reads (rf.sblen_fits && sb_fits_mode() && sb_live == 0), skip allocating and zeroing the 128-byte table; if sb_note flips sb_live
    // during this encode, retry encode_args_slow once with sblen allocated. Never skip on NVN_RT_RESOURCE_STAGE (whose pipeline uses cps_new(..., off=0)) or when g_args_sblen_keep is set.
    int sblen_skip = !g_args_sblen_keep && nvn_stage != NVN_RT_RESOURCE_STAGE && sh->rf.sblen && sh->rf.sblen_fits && sw_on(sb_fits_mode()) && !atomic_load_explicit(&sh->sb_live, memory_order_relaxed);
    uint32_t *sblen = NULL; uint64_t sblen_gpu = 0; __unsafe_unretained id<MTLBuffer> sblen_buf = nil;
    if (sh->rf.sblen && !sblen_skip) { arena_at at = arena_take_u(DMSH_SBLEN_BYTES, &sblen_buf); sblen = (uint32_t *)(void *)at.cpu; sblen_gpu = at.gpu; memset(sblen, 0, DMSH_SBLEN_BYTES); }
    uint64_t sbuf_epoch = g_sbuf_epoch;
    int has_sparse_buf = 0, used_sbq = 0;
    int sbufu_rw_n = 0; uint64_t sbufu_rw_addr[8], sbufu_rw_len[8];
    int sbufp_rw_n = 0, sbufp_rw_over = 0; uint8_t sbufp_rw_reg[8]; uint64_t sbufp_rw_addr[8], sbufp_rw_len[8];
    uint8_t *drv0_cpu = NULL;
    uint64_t pgen = pool_gen_cur();
    int has_rect = atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed);
    int has_border = atomic_load_explicit(&g_border_any, memory_order_relaxed) || border_keep_on();
    int need_rmu = sh->ab_no_rmu ? (sh->ab_no_rmu == 1) : args_need_rmu_build(sh);
    ubo_local_rc urc; urc.probed = 0;
    // Resolve CBUF slots (ub_snap / ubq_find_clean) and pre-probe handle-UBO base pointers outside g_rmu so
    // background threads registering or releasing textures never wait on UBO snapshots.
    int cbuf_done = 0;
    if (need_rmu && !bl) {
        if (!sh->ab_cbuf_only && !g_res_check_on) args_cbuf_only(sh);
        if (sh->ab_cbuf_only == 1 && sh->ab_hu_mask && nvn_stage != NVN_RT_RESOURCE_STAGE) {
            for (unsigned m = sh->ab_hu_mask; m; m &= m - 1) {
                int r = __builtin_ctz(m);
                urc.probed |= (uint16_t)(1u << r);
                urc.base[r] = ubo_rc_base(nvn_stage, r, &urc.sz[r]);
            }
        }
        if (__builtin_expect(!sh->ab_np, 0)) ab_ix_build(sh);
        if (sh->ab_np != 0xff) {
            int cnt = sh->ab_np - 1;
            for (int j = 0; j < cnt; j++) {
                const nvn_rbind *b = &sh->rf.b[sh->ab_ix[j]];
                if (b->kind != NVN_RB_CBUF) continue;
                int reg = b->reg;
                __unsafe_unretained id<MTLBuffer> use;
                slots[b->aid] = cbuf_slot_u(sh, nvn_stage, b, pgen, &use);
                USE(use, MTLResourceUsageRead);
            }
            cbuf_done = 1;
        }
    }
    if (need_rmu) os_unfair_lock_lock(&g_rmu);   // The texture / sampler registration tables may be being grown or rewritten by the game thread
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        int reg = b->reg, aid = b->aid;
        if (b->kind >= NVN_RB_RT_SCENE && b->kind <= NVN_RB_RT_VFT) {
            if (!rt || nvn_stage != NVN_RT_RESOURCE_STAGE) MDIE("[RED] RT argument requested outside ray-tracing dispatch");
            switch (b->kind) {
                case NVN_RB_RT_SCENE: slots[aid]=rt->scene; break;
                case NVN_RB_RT_PARAMETERS: slots[aid]=rt->parameters; break;
                case NVN_RB_RT_ERRORS: slots[aid]=rt->errors; break;
                case NVN_RB_RT_INSTANCE_SBT: slots[aid]=rt->instance_sbt; break;
                case NVN_RB_RT_BANK0: slots[aid]=rt->bank0; break;
                case NVN_RB_RT_BANK3: slots[aid]=rt->bank3; break;
                case NVN_RB_RT_VFT: slots[aid]=rt->vft; break;
            }
            continue;
        }
        if (b->kind == NVN_RB_AS) {
            uint64_t addr = mtl_as_bound_address((unsigned)nvn_stage, (unsigned)reg);
            nvn_as_binding asb;
            slots[aid] = (addr && mtl_as_acquire(addr, &asb)) ? asb.resource_id : 0;
            continue;
        }
        if (b->kind == NVN_RB_GEOMETRY) { slots[aid] = g_geo_bind[reg]; continue; }
        if (b->kind == NVN_RB_CBUF) {
            if (cbuf_done) continue;
            const p_bind_buf *u = reg < 16 ? &S.ubo[nvn_stage][reg] : NULL;
            __unsafe_unretained id<MTLBuffer> use; slots[aid] = cbuf_slot_u(sh, nvn_stage, b, pgen, &use);
            USE(use, MTLResourceUsageRead);
            void *mb; uint64_t mo, g_;
            if (bl && u && u->addr && u->size && mtl_gpu_addr(u->addr, u->size, &mb, &mo, &g_)) {
                PD("B %llu st%d cb reg%d addr=%#llx size=%llu pool=%#llx+%#llx f=%g,%g,%g,%g", g_stat_pass, nvn_stage, reg, (unsigned long long)u->addr, (unsigned long long)u->size,
                   (unsigned long long)(u->addr - mo), (unsigned long long)mo, ((float *)u->addr)[0], ((float *)u->addr)[1], ((float *)u->addr)[2], ((float *)u->addr)[3]);
                // DM_NVN_CBDUMP=directory: also saves the whole uniform block to disk as-is (F<frame>_p<pass>_st<stage>_cb<slot>_<address>.bin), for the ground-truth side to compare byte by byte by guest address
                // DM_NVN_CBDUMP_KEY=shader key: only save for draws using that shader (any stage)
                static const char *cbd, *cbk; static int cbd_init; if (!cbd_init) { cbd = getenv("DM_NVN_CBDUMP"); cbk = getenv("DM_NVN_CBDUMP_KEY"); cbd_init = 1; }
                if (cbd && (!cbk || !strcmp(sh->key, cbk))) {
                    char p[1024]; snprintf(p, sizeof p, "%s/F%llu_p%llu_st%d_cb%d_%llx.bin", cbd, (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass, nvn_stage, reg, (unsigned long long)u->addr);
                    FILE *f = fopen(p, "wb"); if (f) { fwrite((const void *)u->addr, 1, u->size, f); fclose(f); } else RED_ONCE(197, "CBDUMP cannot write %s", p);
                }
            }
        } else if (b->kind == NVN_RB_SAMPU && b->n) {   // the samplers of an array of handles in a uniform buffer: element k = the sampler ID of the handle at the array's base + 8k (see the textures below)
            const nvn_rbind *tb = b->ptex && b->ptex <= sh->rf.nb && sh->rf.b[b->ptex - 1].kind == NVN_RB_TEXU ? &sh->rf.b[b->ptex - 1] : NULL;
            const uint8_t *ubase = NULL; uint64_t ubase_sz = 0;
            if (!(b->soff && b->sreg == DMSH_SREG_C2) && !b->soff && (unsigned)reg < 16) {
                if (!(urc.probed & (1u << reg))) { urc.probed |= (uint16_t)(1u << reg); urc.base[reg] = ubo_rc_base(nvn_stage, reg, &urc.sz[reg]); }
                ubase = urc.base[reg]; ubase_sz = urc.sz[reg];
            }
            for (int k = 0; k < b->n; k++) {   // only registered IDs are looked up: most elements are other data the shader never picks as a handle
                int sid;
                if (__builtin_expect(ubase != NULL, 1)) {
                    int off = b->off + 8 * k;
                    if (off >= 0 && (uint64_t)off + 4 <= ubase_sz) {
                        uint32_t hw; memcpy(&hw, ubase + off, 4);
                        sid = b->raw_id ? (hw ? ubo_samp_id(hw << 20) : SAMP_POOL_ZERO) : ubo_samp_id(hw);
                    } else sid = 0;
                } else sid = sampu_id_rc(&urc, nvn_stage, b, k);
                if (!samp_known(sid)) sid = 0;
                if (bl && (sid || (b->soff && b->sreg == DMSH_SREG_C2 && !k))) PD("B %llu st%d sampu [%d] sid=%d%s", g_stat_pass, nvn_stage, k, sid, b->soff && b->sreg == DMSH_SREG_C2 ? " from c2" : "");
                __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
                uint64_t srid = ss ? samp_rid(sid) : dummy_samp_rid();
                if (ss && (has_rect || (sid > 0 && g_srid_g[sid]))) {
                    int tid = tb ? ubo_tex_id(ubo_local_handle(&urc, nvn_stage, tb->reg, tb->off + 8 * k))
                                 : (!b->raw_id && (!b->soff || b->sreg == DMSH_SREG_C2)) ? ubo_tex_id(ubo_local_handle(&urc, nvn_stage, b->reg, b->off + 8 * k)) : -1;
                    if (tid >= 0 && treg_is_rect(tid)) { uint64_t r_ = 0; id<MTLSamplerState> ru = samp_rect(sid, 0, &r_); if (ru) { ss = ru; srid = r_; } }
                    else if (tid >= 0 && sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) { ss = (__bridge id<MTLSamplerState>)g_sview_g[sid]; srid = g_srid_g[sid]; aniso_lone_log(sh, nvn_stage, sid); }
                }
                slots[aid + k] = srid;
                USE(ss ? ss : dummy_samp(), MTLResourceUsageRead);
            }
        } else if (b->kind == NVN_RB_TEXU && b->n) {   // an array of handles in a uniform buffer that the shader indexes at run time (Ryujinx's texture array from a buffer): element k = the handle
            uint64_t real = 0, ubase_sz = 0;           // at the array's base + 8k (BindlessToArray: 0, or a table's constant offset), the index the shader computes from the handle's offset (an NVN handle is 64-bit)
            const uint8_t *ubase = NULL;
            if ((unsigned)reg < 16) {
                if (!(urc.probed & (1u << reg))) { urc.probed |= (uint16_t)(1u << reg); urc.base[reg] = ubo_rc_base(nvn_stage, reg, &urc.sz[reg]); }
                ubase = urc.base[reg]; ubase_sz = urc.sz[reg];
            }
            for (int k = 0; k < b->n; k++) {
                uint32_t hw = 0;
                if (__builtin_expect(ubase != NULL, 1)) {
                    int off = b->off + 8 * k;
                    if (off >= 0 && (uint64_t)off + 4 <= ubase_sz) memcpy(&hw, ubase + off, 4);
                } else hw = ubo_handle(nvn_stage, reg, b->off + 8 * k);
                int tid = ubo_tex_id(hw); if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok) tid = -1;   // as for the samplers: other data, not a handle
                void *tv = NULL; uint8_t vtt = 0; uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, NULL) : 0; __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
                if (t && !treg_fam_valid(tid, t)) { t = nil; trid = 0; }
                if (t && vtt == MTLTextureTypeTextureBuffer && b->dtt == MTLTextureType2D && b->f1d) { uint64_t r2 = 0; void *rv = tbuf_rows_fast(tid, tv, b, k, tbias, &r2, &vtt, NULL); if (rv) { t = (__bridge id<MTLTexture>)rv; trid = r2; } }
                if (t && vtt != b->dtt) { uint64_t r2 = 0; id<MTLTexture> v = tex_fit_view(tid, t, (MTLTextureType)b->dtt, &r2); t = v; trid = v ? r2 : 0; }   // a handle the shader does not pick here may be another kind
                if (dump) passdump_tex_array(nvn_stage, "texu", k, tid, t != nil, bl);
                if (!t) { t = dummy_tex(b->dtt, b->dpf); trid = g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3]; } else real |= 1ull << k;
                if (b->dtt == (uint8_t)MTLTextureTypeTextureBuffer) t = tbuf_shadow(tid, t, &trid);   // see tbuf_shadow
                slots[aid + k] = trid;
                USE(t, MTLResourceUsageRead);
            }
            if (!(sh->logged & 4)) { sh->logged |= 4; static int nlog; if (nlog++ < 32) MLOG("shader %s (stage %d): an array of %d handles in uniform slot %d, elements %#llx hold textures", sh->key, nvn_stage, b->n, reg, (unsigned long long)real); }
        } else if (b->kind == NVN_RB_SAMP || b->kind == NVN_RB_SAMPT || b->kind == NVN_RB_SAMPU || b->kind == NVN_RB_SAMPI) {   // SAMPT: the sampler part of a combined handle (texture ID | sampler ID << 20); SAMPU: the same, with the handle in a uniform buffer
            if (__builtin_expect(b->bw && !has_border && !bl && !g_ks_watch, 0)) {
                slots[aid] = dummy_samp_rid();
                USE(dummy_samp(), MTLResourceUsageRead);
                continue;
            }
            int sid = bind_sid_rc(&urc, nvn_stage, b);
            __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
            int tid = (ss && (has_rect || (sid > 0 && g_srid_g[sid]))) ? samp_tex_id(sh, nvn_stage, b) : -1;
            int rect = tid >= 0 && treg_is_rect(tid);
            int lone = !rect && ss && sid > 0 && g_srid_g[sid] && tid >= 0 && !nvn_aniso_tex(treg_levels(tid));
            if (b->bw && ss && sid > 0 && g_sview_w[sid]) {   // a twin (dmsh_rewrite.py border_emu) of a sampler whose border colour Metal lacks: the shader corrects its samples
                if (rect) { uint64_t r_ = 0; id<MTLSamplerState> ru = samp_rect(sid, 1, &r_); if (ru) { ss = ru; slots[aid] = r_; } else { ss = (__bridge id<MTLSamplerState>)g_sview_w[sid]; slots[aid] = g_srid_w[sid]; } }
                else if (lone && g_sview_wg[sid]) { ss = (__bridge id<MTLSamplerState>)g_sview_wg[sid]; slots[aid] = g_srid_wg[sid]; }
                else { ss = (__bridge id<MTLSamplerState>)g_sview_w[sid]; slots[aid] = g_srid_w[sid]; }
                bmask |= 1u << (b->bw - 1); memcpy(bk[b->bw - 1], g_sbk[sid], sizeof bk[0]);
            } else if (rect && !b->bw && ss) {
                uint64_t r_ = 0; id<MTLSamplerState> ru = samp_rect(sid, 0, &r_);
                if (ru) { ss = ru; slots[aid] = r_; } else slots[aid] = samp_rid(sid);
            } else if (lone && !b->bw) {   // raised by DM_NVN_ANISO, reading a single-level texture: the game's own state
                ss = (__bridge id<MTLSamplerState>)g_sview_g[sid]; slots[aid] = g_srid_g[sid];
                aniso_lone_log(sh, nvn_stage, sid);
            } else slots[aid] = ss ? samp_rid(sid) : dummy_samp_rid();   // a twin of any other sampler is never sampled
            USE(ss ? ss : dummy_samp(), MTLResourceUsageRead);
            if (bl && sid == SAMP_POOL_ZERO) PD("B %llu st%d samp reg%d sid=0 (reserved pool sampler)", g_stat_pass, nvn_stage, reg);
            if (bl && sid > 0) { int ok = sid < g_nsreg && g_sreg_ok[sid]; samp_par sp = ok ? g_sreg[sid] : (samp_par){0};   // g_rmu is already held in this section
                if (ok) PD("B %llu st%d samp reg%d sid=%d mag=%d min=%d (0 nearest / 1 linear; 2–5 with mips) wrap=%d,%d,%d border=%g,%g,%g,%g lod=%g..%g bias=%g aniso=%g cmp=%d/%d %s", g_stat_pass, nvn_stage, reg, sid, (int)sp.magf, (int)sp.minf,
                           (int)sp.ws, (int)sp.wt, (int)sp.wr, sp.border[0], sp.border[1], sp.border[2], sp.border[3], sp.lod_min, sp.lod_max, sp.lod_bias, sp.aniso, (int)sp.cmp_mode, (int)sp.cmp_func, ss ? "real" : "failed"); }
            if (__builtin_expect(g_ks_watch, 0) && nvn_stage == 1 && sid > 0 && sid < g_nsreg && g_sreg_ok[sid]) ks_record_samp(reg, sid, &g_sreg[sid]);
        } else if (b->kind == NVN_RB_TEX || b->kind == NVN_RB_TEXU) {
            int tid = b->kind == NVN_RB_TEXU ? ubo_tex_id(ubo_local_bind_handle(&urc, nvn_stage, b)) : bound_tex_id(bound_tex(nvn_stage, reg));
            void *tv = NULL; uint8_t vtt = 0; uint32_t vpf = 0; uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, &vpf) : 0; __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
            int snap = fb_snapshot_slot(nvn_stage, t, b->dtt);
            if (snap >= 0) { t = g_fb_use[snap]; trid = g_fb_rid[snap]; vtt = (uint8_t)t.textureType; vpf = (uint32_t)t.pixelFormat; }
            else if (t && !treg_fam_valid(tid, t)) { t = nil; trid = 0; }
            if (t && passdump() && tid >= 0 && tid < g_ntreg) PD("R %llu st%d ser=%llu", g_stat_pass, nvn_stage, g_treg[tid].t.serial);
            if (bl) PD("B %llu st%d tex reg%d tid=%d %s ser=%llu fmt=%lu %lux%lux%lu view_lv=%lu+%lu view_sl=%lu array=%lu target=%lu swz=%d%d%d%d mtl=%p", g_stat_pass, nvn_stage, reg, tid, t ? "real" : "dummy", t && tid >= 0 && tid < g_ntreg ? g_treg[tid].t.serial : 0ull,
                       (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.depth,
                       (unsigned long)(t.parentTexture ? t.parentRelativeLevel : 0), (unsigned long)t.mipmapLevelCount,
                       (unsigned long)(t.parentTexture ? t.parentRelativeSlice : 0), (unsigned long)t.arrayLength, (unsigned long)t.textureType, t ? (int)t.swizzle.red : 0, t ? (int)t.swizzle.green : 0, t ? (int)t.swizzle.blue : 0, t ? (int)t.swizzle.alpha : 0, (__bridge void *)(t.parentTexture ? t.parentTexture : t));
            if (__builtin_expect(g_ks_watch, 0) && nvn_stage == 1 && t) ks_record_tex(t, reg, tid, tid >= 0 && tid < g_ntreg ? g_treg[tid].t.serial : 0ull, 0);
            // A handle in a uniform buffer has no descriptor at build time, so a buffer texture there is declared 2D and read in rows like any 1D integer fetch (Unreal Engine 5.4's vertex factories on the Switch 2: UVs and colours)
            if (t && (b->f1d || b->kind == NVN_RB_TEXU) && vtt == MTLTextureTypeTextureBuffer && b->dtt == MTLTextureType2D) { uint64_t r2 = 0; void *rv = tbuf_rows_fast(tid, (__bridge void *)t, b, 0, tbias, &r2, &vtt, &vpf); if (rv) { t = (__bridge id<MTLTexture>)rv; trid = r2; } }   // see tbuf_as_2d
            if (t && vtt != b->dtt) { uint64_t r2 = 0; id<MTLTexture> v = tex_fit(tid, t, (MTLTextureType)b->dtt, b->dpf, &r2); if (v) { t = v; trid = r2; vtt = (uint8_t)v.textureType; vpf = (uint32_t)v.pixelFormat; }
                // no view fits, and one side is a buffer texture (Octopath Traveler 0: a buffer texture left in a slot a shader reads as a cube): reads of it are undefined, so the slot reads 0
                else if (vtt == MTLTextureTypeTextureBuffer || b->dtt == MTLTextureTypeTextureBuffer) { tex_mis_note(sh, nvn_stage, b->kind == NVN_RB_TEX ? reg : -1, tid, t, (MTLTextureType)b->dtt, "a buffer texture: the slot reads 0 (dummy)"); t = nil; }
                else tex_mis_note(sh, nvn_stage, b->kind == NVN_RB_TEX ? reg : -1, tid, t, (MTLTextureType)b->dtt, "bound as is"); }
            if (t && b->dpf == NVN_DPF_FLOAT && mtl_pf_dpf((MTLPixelFormat)vpf) != NVN_DPF_FLOAT) { uint64_t r2 = 0; id<MTLTexture> v = tex_float_fit(tid, t, &r2); if (v) { t = v; trid = r2; } }   // see tex_float_fit
            if (!t) { t = dummy_tex(b->dtt, b->dpf); trid = g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3]; }
            else if (b->dtt == (uint8_t)MTLTextureTypeTextureBuffer) t = tbuf_shadow(tid, t, &trid);   // see tbuf_shadow
            slots[aid] = trid;
            USE(t, MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_IMG || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ) {   // Storage image: NVN image slot r (BindImages) ↔ D3D u_r, or its handle in a uniform buffer (IMGU) or NVN2 push constants (IMGQ)
            if (rt) {
                if (b->kind != NVN_RB_IMG || (unsigned)reg >= DMSH_RT_IMAGE_SLOTS)
                    MDIE("[RED] unsupported RT image binding class or slot");
                int component = b->dpf == NVN_DPF_SINT ? 1 : b->dpf == NVN_DPF_UINT ? 2 : b->dpf == NVN_DPF_FLOAT ? 0 : 3;
                if (rt->image_class[reg] != component) {
                    // Only the matching formatted-store branch executes. Keep
                    // every other declared Metal image well-typed without
                    // reinterpreting the actual image's format.
                    id<MTLTexture> dummy=dummy_img(b->dtt,b->dpf);
                    slots[aid]=dummy.gpuResourceID._impl;USE(dummy,MTLResourceUsageRead|MTLResourceUsageWrite);continue;
                }
            }
            int tid = b->kind == NVN_RB_IMGU ? ubo_tex_id(ubo_local_handle(&urc, nvn_stage, reg, b->off)) : b->kind == NVN_RB_IMGQ ? ubo_tex_id(push_handle(nvn_stage, b->off)) : reg < 32 ? bound_tex_id(bound_img(nvn_stage, reg)) : -1;
            uint64_t trid; int real; uint8_t img_tt = 0;
            __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)img_binding_tt(tid, b, &trid, &real, &img_tt);
            int snap = real && g_fb_n && !b->rw && !b->atom && fb_image_view(tid, b, t) ? fb_snapshot_slot(nvn_stage, t, b->dtt) : -1;
            if (snap >= 0) { t = g_fb_use[snap]; trid = g_fb_rid[snap]; img_tt = (uint8_t)t.textureType; }
            else if (real && !b->rw && !b->atom && !treg_fam_valid(tid, t)) { t = dummy_img(b->dtt, b->dpf); trid = g_dummy_img_rid[b->dtt % DMY_NT][b->dpf & 3]; real = 0; img_tt = (uint8_t)b->dtt; }
            if (__builtin_expect(g_ks_watch, 0) && nvn_stage == 1 && real) ks_record_tex(t, reg, tid, tid >= 0 && tid < g_ntreg ? g_treg[tid].t.serial : 0ull, 1);
            if (real && img_tt == MTLTextureTypeTextureBuffer) {   // a buffer image: its view starts before its offset, and the shader moves its coordinates by the elements in between (tbuf_lead)
                uint32_t lead = tbuf_lead(tid, t);
                if (b->tbx) { if (tbias) tbias[b->tbx - 1] = lead; }
                else if (lead) RED_ONCE(119, "buffer image whose view starts %u elements before it (below Metal's view alignment), in shader %s (stage %d) with no offset table entry for it (an array of images, or past %d of them): its accesses land %u elements early",
                                        lead, sh->key, nvn_stage, DMSH_TBIAS_SLOTS, lead);
                if (b->rw || b->atom) {
                    const tex_t *bt = tid >= 0 && tid < g_ntreg && g_treg[tid].ok ? &g_treg[tid].t : NULL;
                    if (bt && bt->mem && bt->d.target == NVN_TEXTURE_TARGET_BUFFER) {
                        int bw, bh, bpb = nvn_fmt_bpb(bt->d.format, &bw, &bh);
                        // Buffer images write guest memory directly. CPU consumers, including
                        // indirect geometry draws, must see these writes in the hazard tracker.
                        if (bpb && bt->d.width) {
                            uint64_t bytes = (uint64_t)bt->d.width * (uint64_t)bpb;
                            sbw_note((uint64_t)(uintptr_t)bt->mem, bytes, SBW_GPU);
                            if (sbufu_rw_n < 4) { sbufu_rw_addr[sbufu_rw_n] = (uint64_t)(uintptr_t)bt->mem; sbufu_rw_len[sbufu_rw_n] = bytes; sbufu_rw_n++; } else sbufp_rw_over = 1;
                        }
                    }
                }
            } else if (real && (b->rw || b->atom)) {
                // Buffer-backed linear images (LINEAR / LINEAR_RENDER_TARGET, tex_linear) also write guest pool memory directly.
                // Record the range in the GPU write tracker so submit-time snapshots (b2tq / ubq / sbq) and cross-submission
                // hazard checks do not serve stale pre-dispatch bytes (Super Mega Baseball 3's GPU BC3/BC5 compressor writes a
                // linear RGBA32UI image and immediately CopyBufferToTextures its pool memory into the compressed atlas).
                const tex_t *bt = tid >= 0 && tid < g_ntreg && g_treg[tid].ok ? &g_treg[tid].t : NULL;
                if (__builtin_expect(bt && bt->mem && (bt->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)), 0)) {
                    id<MTLTexture> base = t; while (base.parentTexture) base = base.parentTexture;
                    if (base.buffer) {
                        uint64_t bytes = (uint64_t)tex_linear_row(bt) * (bt->d.height ? bt->d.height : 1u);
                        if (bytes) {
                            sbw_note((uint64_t)(uintptr_t)bt->mem, bytes, SBW_GPU);
                            if (sbufu_rw_n < 4) { sbufu_rw_addr[sbufu_rw_n] = (uint64_t)(uintptr_t)bt->mem; sbufu_rw_len[sbufu_rw_n] = bytes; sbufu_rw_n++; } else sbufp_rw_over = 1;
                        }
                    }
                }
            }
            if (b->atom && !img_atomic_ok(t, b)) {   // see dummy_img_atomic; an unbound slot's write sink is not atomic-capable either
                if (real) { id<MTLTexture> base = t; while (base.parentTexture) base = base.parentTexture;
                    RED_ONCE(93, "image atomics on a texture Metal cannot run them on (shader %s stage %d slot %d texture ID %d: Metal format %lu of base format %lu, type %lu for %u, %s): they go to a write sink",
                             sh->key, nvn_stage, reg, tid, (unsigned long)t.pixelFormat, (unsigned long)base.pixelFormat, (unsigned long)t.textureType, b->dtt, base.usage & MTLTextureUsageShaderWrite ? "shader-writable" : "not shader-writable"); }
                t = dummy_img_atomic(b->dtt, b->dpf, b->atom == 2); trid = t.gpuResourceID._impl; real = 0;
            } else if (b->atom && !(sh->logged & 2)) { sh->logged |= 2; static int nlog; const tex_t *tt = tid >= 0 && tid < g_ntreg && g_treg[tid].ok ? &g_treg[tid].t : NULL;
                if (tt && nlog++ < 8) MLOG("shader %s (stage %d): image atomics on image slot %d, texture ID %d (target %d, %s, %llu bytes)", sh->key, nvn_stage, reg, tid, (int)tt->d.target,
                                           tt->d.target == NVN_TEXTURE_TARGET_BUFFER || (tt->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) ? "linear" : "block-linear", (unsigned long long)tt->L.size); }
            if (passdump()) PD("W %llu st%d reg%d tid=%d %s ser=%llu fmt=%lu %lux%lu view_sl=%lu array=%lu target=%lu shader wants target %u", g_stat_pass, nvn_stage, reg, tid, real ? "real" : "dummy", real && tid >= 0 && tid < g_ntreg ? g_treg[tid].t.serial : 0ull,
                                  (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height, (unsigned long)(t.parentTexture ? t.parentRelativeSlice : 0), (unsigned long)t.arrayLength, (unsigned long)t.textureType, (unsigned)b->dtt);
            slots[aid] = trid;
            USE(t, snap >= 0 ? MTLResourceUsageRead : MTLResourceUsageRead | MTLResourceUsageWrite);
        } else if (b->kind == NVN_RB_TBUF || b->kind == NVN_RB_TBUFU) {   // Typed buffer: the buffer texture (target BUFFER) in texture slot r, or its handle in a uniform buffer (TBUFU)
            // A type-1 handle ORs two words, in either order, even for a samplerless fetch. Civilization VI's glyph vertices take the texture ID from the second word;
            // reading only the first (sampler) word bound the dummy buffer and collapsed the text. Use the same complete handle as ordinary bindless textures.
            int tid = b->kind == NVN_RB_TBUFU ? ubo_tex_id(ubo_local_bind_handle(&urc, nvn_stage, b)) : bound_tex_id(bound_tex(nvn_stage, reg));
            void *tv = NULL; uint8_t vtt = 0; uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, NULL) : 0; __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
            if (t && vtt != MTLTextureTypeTextureBuffer) { tex_mis_note(sh, nvn_stage, reg, tid, t, MTLTextureTypeTextureBuffer, "a buffer slot: it reads 0 (dummy)"); t = nil; }
            if (bl) PD("B %llu st%d tbuf reg%d tid=%d %s ser=%llu fmt=%#x n=%u mem=%p", g_stat_pass, nvn_stage, reg, tid, t ? "real" : "dummy", t && tid >= 0 && tid < g_ntreg ? g_treg[tid].t.serial : 0ull,
                       tid >= 0 && tid < g_ntreg ? g_treg[tid].t.d.format : 0, tid >= 0 && tid < g_ntreg ? g_treg[tid].t.d.width : 0, tid >= 0 && tid < g_ntreg ? (void *)g_treg[tid].t.mem : NULL);
            if (!t) { t = dummy_tbuf(b->dpf); trid = g_dummy_tbuf_rid[b->dpf & 3]; }
            else if (b->tbx) { if (tbias) tbias[b->tbx - 1] = tbuf_lead(tid, t); }   // read in place, the shader moving its coordinates by the elements before it (tbuf_lead)
            else t = tbuf_shadow(tid, t, &trid);   // see tbuf_shadow
            slots[aid] = trid;
            USE(t, MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_TEXD) {   // dynamic c2 slot array (DMSH_KIND_TEX_C2D): element k = the texture in slot k (combined, else separate), since c2 holds slot indices for this shader (see DRV2 below)
            uint64_t real = 0;   // the elements that got a texture of the declared kind (logged on the shader's first encode: logged bit 0)
            for (int k = 0; k < b->n; k++) {
                uint64_t hk = k < 128 ? (S.tex[nvn_stage][k] ? S.tex[nvn_stage][k] : S.tex[nvn_stage][NVN_SEPTEX_SLOT0 + k]) : 0; int tid = bound_tex_id(bound_handle(hk));
                void *tv = NULL; uint8_t vtt = 0; uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, NULL) : 0; __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
                if (t && !treg_fam_valid(tid, t)) { t = nil; trid = 0; }
                if (b->dtt == (uint8_t)MTLTextureTypeTextureBuffer) {
                    if (t && vtt != MTLTextureTypeTextureBuffer) t = nil;   // a slot the shader does not pick here may hold another kind of texture
                    if (!t) { t = dummy_tbuf(b->dpf); trid = g_dummy_tbuf_rid[b->dpf & 3]; }
                    else if (b->tbx) { if (tbias) tbias[b->tbx - 1 + k] = tbuf_lead(tid, t); }   // in place, element k's entry (tbuf_lead)
                    else t = tbuf_shadow(tid, t, &trid);   // see tbuf_shadow
                } else {
                    if (t && vtt == MTLTextureTypeTextureBuffer && b->dtt == MTLTextureType2D && b->f1d) { uint64_t r2 = 0; void *rv = tbuf_rows_fast(tid, tv, b, k, tbias, &r2, &vtt, NULL); if (rv) { t = (__bridge id<MTLTexture>)rv; trid = r2; } }
                    if (t && vtt != b->dtt) { uint64_t r2 = 0; id<MTLTexture> v = tex_fit_view(tid, t, (MTLTextureType)b->dtt, &r2); t = v; trid = v ? r2 : 0; }
                    if (!t) { t = dummy_tex(b->dtt, b->dpf); trid = g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3]; }
                }
                int bound = tv && trid && trid != g_dummy_tbuf_rid[b->dpf & 3] && trid != g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3];
                if (bound) real |= 1ull << k;
                if (dump) passdump_tex_array(nvn_stage, "texd", k, tid, bound, bl);
                slots[aid + k] = trid;
                USE(t, MTLResourceUsageRead);
            }
            if (!(sh->logged & 1)) { sh->logged |= 1; static int nlog; if (nlog++ < 32) MLOG("shader %s (stage %d): dynamic texture handles, slots %#llx of its %d-entry array hold %s", sh->key, nvn_stage,
                (unsigned long long)real, b->n, b->dtt == (uint8_t)MTLTextureTypeTextureBuffer ? "buffer textures" : "textures"); }
        } else if (b->kind == NVN_RB_TEXP || b->kind == NVN_RB_SAMPP) {   // a pool indexed by the handle's ID (see pool_gpu)
            __unsafe_unretained id<MTLBuffer> pb = nil;
            if (nvn_stage == 1 && b->kind == NVN_RB_TEXP) pb = fb_pool_table(b);
            slots[aid] = pb ? pb.gpuAddress : b->kind == NVN_RB_SAMPP ? pool_gpu(1, 0, 0, S.samp_base, &pb) : pool_gpu(0, b->dtt, b->dpf, S.tex_base, &pb);
            USE(pb, MTLResourceUsageRead);
            if (b->f1d) {
                __unsafe_unretained id<MTLBuffer> buffers = nil, ubuffers = nil, sbuffers = nil;
                uint64_t buffer_address = pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, S.tex_base, &buffers);
                uint64_t ubuffer_address = pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, S.tex_base, &ubuffers);
                uint64_t sbuffer_address = pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_SINT, S.tex_base, &sbuffers);
                uint32_t rn = *(const uint32_t *)pb.contents;
                uint32_t bn = *(const uint32_t *)buffers.contents;
                uint32_t un = *(const uint32_t *)ubuffers.contents;
                uint32_t sn = *(const uint32_t *)sbuffers.contents;
                uint64_t rows[DMSH_POOL_ROW_WORDS] = {MIN(MIN(rn, bn), MIN(un, sn)), slots[aid], buffer_address, ubuffer_address, sbuffer_address};
                __unsafe_unretained id<MTLBuffer> header;
                arena_at hat = arena_take_u(sizeof rows, &header);
                memcpy(hat.cpu, rows, sizeof rows);
                slots[aid] = hat.gpu;
                USE(buffers, MTLResourceUsageRead);
                USE(ubuffers, MTLResourceUsageRead);
                USE(sbuffers, MTLResourceUsageRead);
                USE(header, MTLResourceUsageRead);
            }
            if (bl) PD("B %llu st%d %s pool base %d", g_stat_pass, nvn_stage, b->kind == NVN_RB_SAMPP ? "sampler" : "texture", b->kind == NVN_RB_SAMPP ? S.samp_base : S.tex_base);
        } else if (b->kind == NVN_RB_TEXQUERY) {
            id<MTLBuffer> table = tex_query_table(S.tex_base);
            slots[aid] = table.gpuAddress;
            USE(table, MTLResourceUsageRead);
            if (bl) PD("B %llu st%d texture query table base %d", g_stat_pass, nvn_stage, S.tex_base);
        } else if (b->kind == NVN_RB_TEXMETA) {
            int tid = bound_tex_id(bound_tex(nvn_stage, reg));
            uint32_t row[DMSH_TEX_QUERY_WORDS] = {0};
            if (tid >= 0 && tid < g_ntreg) tex_query_row(&g_treg[tid], row);
            __unsafe_unretained id<MTLBuffer> mb;
            arena_at at = arena_take_u(sizeof row, &mb);
            memcpy(at.cpu, row, sizeof row);
            slots[aid] = at.gpu;
            USE(mb, MTLResourceUsageRead);
            if (bl) PD("B %llu st%d texmeta reg%d tid=%d %ux%ux%u l=%u s=%u m=%u", g_stat_pass, nvn_stage, reg, tid, row[0], row[1], row[2], row[3], row[4], row[5]);
        } else if (b->kind == NVN_RB_IMGP) {   // the image pool, indexed by the image ID the shader loads (see img_pool_gpu)
            __unsafe_unretained id<MTLBuffer> pb = nil;
            img_pool_note_bound(nvn_stage);
            slots[aid] = img_pool_gpu(b, S.tex_base, &pb);
            USE(pb, MTLResourceUsageRead);
            if (bl) PD("B %llu st%d image pool base %d", g_stat_pass, nvn_stage, S.tex_base);
        } else if (b->kind == NVN_RB_TEXH || b->kind == NVN_RB_SAMPH) {   // a table of a uniform buffer's handles (see htab_gpu)
            __unsafe_unretained id<MTLBuffer> pb = nil;
            slots[aid] = htab_gpu(nvn_stage, b, &pb);
            USE(pb, MTLResourceUsageRead);
            if (bl) PD("B %llu st%d %s table of uniform slot %d +%#x", g_stat_pass, nvn_stage, b->kind == NVN_RB_SAMPH ? "sampler" : "texture", reg, b->off);
        } else if (b->kind == NVN_RB_TEXA) {   // an array of the driver table's handles that the shader indexes at run time (nvn_refl.h): element k = the texture of the c2 word at off + 8k
            uint64_t real = 0;                  // (elements past 63 are not in the log's mask)
            for (int k = 0; k < b->n; k++) {
                int tid = bound_tex_id(c2_handle(nvn_stage, b->off + 8u * k));   // a separate sampler word ORed in (soff) holds only a sampler ID
                void *tv = NULL; uint8_t vtt = 0; uint64_t trid = tid >= 0 ? tex_fast_rid_meta(tid, &tv, &vtt, NULL) : 0; __unsafe_unretained id<MTLTexture> t = (__bridge id<MTLTexture>)tv;
                if (t && !treg_fam_valid(tid, t)) { t = nil; trid = 0; }
                if (t && vtt == MTLTextureTypeTextureBuffer && b->dtt == MTLTextureType2D && b->f1d) { uint64_t r2 = 0; void *rv = tbuf_rows_fast(tid, tv, b, k, tbias, &r2, &vtt, NULL); if (rv) { t = (__bridge id<MTLTexture>)rv; trid = r2; } }
                if (t && vtt != b->dtt) { uint64_t r2 = 0; id<MTLTexture> v = tex_fit_view(tid, t, (MTLTextureType)b->dtt, &r2); t = v; trid = v ? r2 : 0; }   // an element the shader does not pick here may be another kind
                if (dump) passdump_tex_array(nvn_stage, "texa", k, tid, t != nil, bl);
                if (!t) { t = dummy_tex(b->dtt, b->dpf); trid = g_dummy_tex_rid[b->dtt % DMY_NT][b->dpf & 3]; } else if (k < 64) real |= 1ull << k;
                if (b->dtt == (uint8_t)MTLTextureTypeTextureBuffer) {
                    if (b->tbx) { if (tbias) tbias[b->tbx - 1 + k] = tbuf_lead(tid, t); }   // in place, element k's entry (tbuf_lead; 0 for a dummy)
                    else t = tbuf_shadow(tid, t, &trid);   // see tbuf_shadow
                }
                slots[aid + k] = trid;
                USE(t, MTLResourceUsageRead);
            }
            if (!(sh->logged & 8)) { sh->logged |= 8; static int nlog; if (nlog++ < 32) MLOG("shader %s (stage %d): an array of %d driver-table handles from c2 byte %#x, elements %#llx hold textures", sh->key, nvn_stage, b->n, b->off, (unsigned long long)real); }
        } else if (b->kind == NVN_RB_SAMPA) {   // its samplers: element k = the sampler of the handle at c2 byte off + 8k, ORed with the separate sampler word at soff (handle type 1) as the GPU does
            uint64_t sw = b->soff ? c2_handle(nvn_stage, b->soff) : 0;
            for (int k = 0; k < b->n; k++) {
                uint64_t th = c2_handle(nvn_stage, b->off + 8u * k), h = th | sw;
                int sid = b->soff && !sw ? (int)(h >> 20) : bound_samp_id(h);
                // A full c2 array extends into the sampler table. ORing two sampler words there
                // can invent an ID. Resolve only registered candidates, as for SAMPU arrays.
                if (sw && (th >> 20) && !samp_known(sid)) sid = 0;
                __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
                uint64_t srid = ss ? samp_rid(sid) : dummy_samp_rid();
                if (ss && (atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) || (sid > 0 && g_srid_g[sid]))) {
                    int tid = bound_tex_id(th);
                    if (treg_is_rect(tid)) { uint64_t r_ = 0; id<MTLSamplerState> ru = samp_rect(sid, 0, &r_); if (ru) { ss = ru; srid = r_; } }
                    else if (sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) {
                        ss = (__bridge id<MTLSamplerState>)g_sview_g[sid]; srid = g_srid_g[sid];
                        aniso_lone_log(sh, nvn_stage, sid);
                    }
                }
                slots[aid + k] = srid;
                USE(ss ? ss : dummy_samp(), MTLResourceUsageRead);
            }
        } else if (b->kind == NVN_RB_SAMPD) {   // its samplers: element k = the separate sampler in slot k, else the sampler of a combined handle in texture slot k
            for (int k = 0; k < b->n; k++) {
                int sid = k < 128 ? (int)(bound_handle(S.samp[nvn_stage][k]) >> 20) : 0, comb = 0;
                uint64_t th = 0;
                if (!sid && k < NTEX) { th = bound_handle(S.tex[nvn_stage][k]); sid = bound_samp_id(th); comb = 1; }
                __unsafe_unretained id<MTLSamplerState> ss = sid ? (__bridge id<MTLSamplerState>)samp_fast(sid) : nil;
                uint64_t srid = ss ? samp_rid(sid) : dummy_samp_rid();
                if (comb && ss && (atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) || (sid > 0 && g_srid_g[sid]))) {
                    int tid = bound_tex_id(th);
                    if (treg_is_rect(tid)) { uint64_t r_ = 0; id<MTLSamplerState> ru = samp_rect(sid, 0, &r_); if (ru) { ss = ru; srid = r_; } }
                    else if (sid > 0 && g_srid_g[sid] && !nvn_aniso_tex(treg_levels(tid))) {
                        ss = (__bridge id<MTLSamplerState>)g_sview_g[sid]; srid = g_srid_g[sid];
                        aniso_lone_log(sh, nvn_stage, sid);
                    }
                }
                slots[aid + k] = srid;
                USE(ss ? ss : dummy_samp(), MTLResourceUsageRead);
            }
        } else if (b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_UBOP) {   // B: storage buffers / compute-stage uniforms are device pointers; the address is taken by NVN slot
            const p_bind_buf *u = reg < 16 ? (b->kind == NVN_RB_UBOP ? &S.ubo[nvn_stage][reg] : &S.ssbo[nvn_stage][reg]) : NULL;
            void *mb; uint64_t mo, gpu, blen = 0;
            // Bind the first Metal buffer directly. A sized sparse binding can also address later mapped pages through sbuf_sparse.
            // In NVN, BindStorageBuffer with a non-zero address and size == 0 binds an unbounded storage buffer (BotW particles, DKB ModelCluster);
            // BindUniformBuffer with size == 0 unbinds the slot (zero/dummy).
            int hit = 0;
            int can_vbp = u && u->addr && u->size && pc_tp() == g_pc_rep_tp;
            if (can_vbp) {
                const pc_ent *vc = vbp_lookup_ref(pgen, u->addr, u->size, &gpu);
                if (vc) { mb = (__bridge void *)vc->buf; mo = u->addr - vc->base; blen = vc->blen; hit = 1; }
            }
            if (!hit) {
                hit = u && u->addr && (u->size ? mtl_gpu_addr_len(u->addr, u->size, &mb, &mo, &gpu, &blen)
                                               : (b->kind == NVN_RB_SBUFP && mtl_gpu_addr_len_why(u->addr, MTL_LEN_UNKNOWN, &mb, &mo, &gpu, &blen, "SBUFP size=0")));
                if (hit && can_vbp) { const pc_ent *c = pc_get(u->addr, u->size); if (c && c->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(pgen, u->addr, c); }
            }
            if (!hit && u && u->addr && u->size > 1) {
                uint64_t plo = 0, phi = 0;
                uint64_t clamped = mtl_pool_span(u->addr, &plo, &phi) && phi > u->addr && u->size > phi - u->addr ? phi - u->addr : 1;
                if (mtl_gpu_addr_len(u->addr, clamped, &mb, &mo, &gpu, &blen) || (clamped > 1 && mtl_gpu_addr_len(u->addr, 1, &mb, &mo, &gpu, &blen))) {
                    hit = 1;
                    static int once; if (!once++) MLOG("storage buffer %#llx bound with %llu bytes, first Metal buffer covers %llu bytes (first such binding)",
                                                       (unsigned long long)u->addr, (unsigned long long)u->size, (unsigned long long)(blen - mo));
                }
            }
            uint64_t room = hit && blen > mo ? blen - mo : 0;
            sb_note(sh, b, u, room);
            uint64_t sparse = u && u->size ? sbuf_sparse(sblen, b, u->addr, u->size, room) : 0;
            has_sparse_buf |= sparse != 0;
            if (hit) {
                __unsafe_unretained id<MTLBuffer> buf = (__bridge id<MTLBuffer>)mb;
                sbq_slot *qs = nvn_stage == 5 && b->kind == NVN_RB_SBUFP && !sparse && u->size && (!b->rw || (reg < 32 && (sh->sb_ro >> reg & 1))) && u->size <= SBQ_MAX && mtl_sb_snap_on() ? sbq_find(sh, u->addr, u->size) : NULL;
                if (qs) {
                    used_sbq = 1;
                    slots[aid] = qs->gpu; USE((__bridge id<MTLBuffer>)qs->buf, MTLResourceUsageRead);
                    sblen_put_len(sblen, b, qs->len, 0);
                } else {
                    slots[aid] = gpu; USE(buf, b->rw ? MTLResourceUsageRead | MTLResourceUsageWrite : MTLResourceUsageRead);
                    sblen_put_len(sblen, b, blen, mo);
                }
            } else { slots[aid] = dummy_buf_gpu(); USE(dummy_buf(), MTLResourceUsageRead); sblen_put_len(sblen, b, 0, 0); }
            if (b->rw && b->kind == NVN_RB_SBUFP && !(reg < 32 && (sh->sb_ro >> reg & 1))) {
                uint64_t wlen = (hit || sparse) ? (sparse ? sparse : MIN(sbw_len(u->size, mb, mo), room)) : 0;
                if (hit || sparse) sbw_note(u->addr, wlen, SBW_GPU);
                if (!sparse && sbufp_rw_n < 8) { sbufp_rw_reg[sbufp_rw_n] = (uint8_t)reg; sbufp_rw_addr[sbufp_rw_n] = (hit ? u->addr : 0); sbufp_rw_len[sbufp_rw_n] = wlen; sbufp_rw_n++; }
                else if (sparse || sbufp_rw_n >= 8) sbufp_rw_over = 1;
            }
            if (bl) PD("B %llu st%d sbufp reg%d %s addr=%#llx size=%llu %s direct=%llu sparse=%llu", g_stat_pass, nvn_stage, reg,
                       hit ? "real" : "dummy", u ? (unsigned long long)u->addr : 0ull, u ? (unsigned long long)u->size : 0ull,
                       b->rw ? "rw" : "ro", (unsigned long long)room, (unsigned long long)sparse);
        } else if (b->kind == NVN_RB_SBUFU) {   // B: a storage buffer whose GPU address the game keeps in its own uniform buffer (Monster Hunter Rise's compute shaders: c3 + 0x38); read like a bindless handle
            uint64_t addr = 0; ubo_local_read(&urc, nvn_stage, reg, b->off, 8, &addr); addr = ucb_handle_addr(addr);
            void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int whole_ord = 0, hit = 0;
            int can_vbp = addr && pc_tp() == g_pc_rep_tp;
            if (can_vbp) {
                const pc_ent *vc = vbp_lookup_ref(pgen, addr, MTL_LEN_UNKNOWN, &gpu);
                if (vc) { mb = (__bridge void *)vc->buf; mo = addr - vc->base; blen = vc->blen; whole_ord = vc->whole_ord; hit = 1; }
            }
            if (!hit) {
                hit = addr && mtl_lookup_why_ex(addr, MTL_LEN_UNKNOWN, "SBUFU", &mb, &mo, &gpu, &blen, &whole_ord);
                if (hit && can_vbp) { const pc_ent *c = pc_get(addr, MTL_LEN_UNKNOWN); if (c && c->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(pgen, addr, c); }
            }
            sb_note_addr(sh, b, addr, hit, whole_ord);
            if (hit) { slots[aid] = gpu; USE((__bridge id<MTLBuffer>)mb, b->rw ? MTLResourceUsageRead | MTLResourceUsageWrite : MTLResourceUsageRead);
                       if (b->rw) { uint64_t wlen = blen > mo ? blen - mo : 0; uint64_t prev_rc = g_ubo_rc_gen; sbw_note(addr, wlen, SBW_GPU); if (g_ubo_rc_gen != prev_rc) urc.probed = 0; if (sbufu_rw_n < 8) { sbufu_rw_addr[sbufu_rw_n] = addr; sbufu_rw_len[sbufu_rw_n] = wlen; sbufu_rw_n++; } else sbufp_rw_over = 1; }
                       sblen_put_len(sblen, b, blen, mo); }   // size not known: bounded by the buffer that holds it
            else { slots[aid] = dummy_buf_gpu(); USE(dummy_buf(), MTLResourceUsageRead); sblen_put_len(sblen, b, 0, 0); }
            if (bl) PD("B %llu st%d sbufu reg%d+%#x addr=%#llx %s", g_stat_pass, nvn_stage, reg, b->off, (unsigned long long)addr, b->rw ? "rw" : "ro");
        } else if (b->kind == NVN_RB_SBUFQ) {   // B: a storage buffer whose GPU address the game pushed (c[24] at b->off, both blocks: PRAGMATA's compute buffer entries); resolved like NVN_RB_SBUFU
            uint64_t addr = 0; const uint8_t *pb = S.push[nvn_stage == 5 ? 1 : 0]; if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
            addr = ucb_handle_addr(addr);
            void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int whole_ord = 0, hit = 0;
            int can_vbp = addr && pc_tp() == g_pc_rep_tp;
            if (can_vbp) {
                const pc_ent *vc = vbp_lookup_ref(pgen, addr, MTL_LEN_UNKNOWN, &gpu);
                if (vc) { mb = (__bridge void *)vc->buf; mo = addr - vc->base; blen = vc->blen; whole_ord = vc->whole_ord; hit = 1; }
            }
            if (!hit) {
                hit = addr && mtl_lookup_why_ex(addr, MTL_LEN_UNKNOWN, "SBUFQ", &mb, &mo, &gpu, &blen, &whole_ord);
                if (hit && can_vbp) { const pc_ent *c = pc_get(addr, MTL_LEN_UNKNOWN); if (c && c->buf == (__bridge id<MTLBuffer>)mb) vbp_insert_addr(pgen, addr, c); }
            }
            sb_note_addr(sh, b, addr, hit, whole_ord);
            if (hit) { slots[aid] = gpu; USE((__bridge id<MTLBuffer>)mb, b->rw ? MTLResourceUsageRead | MTLResourceUsageWrite : MTLResourceUsageRead);
                       if (b->rw) { uint64_t wlen = blen > mo ? blen - mo : 0; uint64_t prev_rc = g_ubo_rc_gen; sbw_note(addr, wlen, SBW_GPU); if (g_ubo_rc_gen != prev_rc) urc.probed = 0; if (sbufu_rw_n < 8) { sbufu_rw_addr[sbufu_rw_n] = addr; sbufu_rw_len[sbufu_rw_n] = wlen; sbufu_rw_n++; } else sbufp_rw_over = 1; }
                       sblen_put_len(sblen, b, blen, mo); }
            else { slots[aid] = dummy_buf_gpu(); USE(dummy_buf(), MTLResourceUsageRead); sblen_put_len(sblen, b, 0, 0);
                   // An unmapped page of a sparse pool's reservation reads 0 on the GPU, as the dummy does: Resident Evil 4's 0ee0c5f004239ce2 at frame 5 is pushed an address 0x4400000 into
                   // a 1 GB sparse pool, on a page the game has not mapped by then. Noted once, not red; any other address is
                   static int sp_noted; int nvn_vpool_unmapped(uint64_t); int sp = (!sp_noted || !atomic_load_explicit(&g_red_once[165], memory_order_relaxed)) && nvn_vpool_unmapped(addr);
                   if (sp && !sp_noted) { sp_noted = 1; MLOG("shader %s: the buffer address the game pushed at c[24] + %#x, %#llx, is an unmapped page of a sparse pool: bound to the zero buffer, as the GPU reads such a page as 0 (frame %llu)",
                                                             sh->key, b->off, (unsigned long long)addr, (unsigned long long)atomic_load(&g_cur_frame)); }
                   else if (!sp && !atomic_load_explicit(&g_red_once[165], memory_order_relaxed)) { char note[400]; dm_gfx_addr_note(addr, note, sizeof note);   // what is known of it: a sparse pool's page, a texture's storage
                       RED_ONCE(165,"shader %s: the buffer address the game pushed at c[24] + %#x is %#llx, in no memory pool: bound to a dummy buffer (frame %llu;%s)", sh->key, b->off, (unsigned long long)addr, (unsigned long long)atomic_load(&g_cur_frame), note); } }
            if (bl) PD("B %llu st%d sbufq push+%#x addr=%#llx %s", g_stat_pass, nvn_stage, b->off, (unsigned long long)addr, b->rw ? "rw" : "ro");
        } else if (b->kind == NVN_RB_C1) {      // B: the shader's own constant segment, materialized lazily on first bind
            c1_ensure(sh);
            id<MTLBuffer> cb = sh->c1buf ? sh->c1buf : zero_bank();   // c1 has length 0 or all zeros yet the shader still declares it: reads 0
            slots[aid] = (sh->c1buf ? sh->c1_gpu : zero_bank_gpu()) + (sh->c1buf ? sh->c1off : 0);
            USE(cb, MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_GMEM || b->kind == NVN_RB_GMEML) {   // B: the memory pool table for addresses traced to no storage buffer (gmem_map), and the write log of those stores (gml_take)
            if (!raw_map) raw_map = gmem_map_for_encode();   // the log and the shader share one table; gmem_commit_patch refreshes both at cb_seal
            slots[aid] = b->kind == NVN_RB_GMEM ? raw_map.gpuAddress : gml_take(raw_map);
            if (b->kind == NVN_RB_GMEM) gmem_aid = aid; else gml_taken = 1;
            if (bl && b->kind == NVN_RB_GMEM) PD("B %llu st%d gmem %s", g_stat_pass, nvn_stage, b->rw ? "rw" : "ro");
        } else if (b->kind == NVN_RB_SUPPORT) {   // support_buffer: scale 1.0, BGRA swap 0, viewport transform not disabled (viewport fields are not read)
            slots[aid] = support_gpu();
            USE(support_buf(), MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_CBSIZE) {   // the uniform slots' bound sizes (cbsize_table_u)
            __unsafe_unretained id<MTLBuffer> db; slots[aid] = cbsize_table_u(nvn_stage, &db); USE(db, MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_TBIAS) {   // the buffer textures' element offsets (tbias above), filled as the bindings are encoded
            slots[aid] = tbias_gpu; USE(tbias_buf, MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_SBLEN) {   // the bounded storage buffers' lengths (sblen above), filled as they are encoded
            if (sblen_skip) { slots[aid] = zero_bank_gpu(); USE(zero_bank(), MTLResourceUsageRead); }
            else { slots[aid] = sblen_gpu; USE(sblen_buf, MTLResourceUsageRead); }
        } else if (b->kind == NVN_RB_PUSH) {   // NVN2 push constants (c[24]): the stage group's current block (cached per arena epoch and push generation)
            __unsafe_unretained id<MTLBuffer> db;
            slots[aid] = push_buf_u(nvn_stage == 5 ? 1 : 0, &db);
            USE(db, MTLResourceUsageRead);
        } else if (b->kind == NVN_RB_DRV0 || b->kind == NVN_RB_DRV2) {
            // NVN driver constant segments: those proven unread by static analysis at packaging time are supplied as 0; those read are filled on the spot from the current bindings - c0 = storage buffer table (base + 0x10 r: address 64 bits, size 32 bits),
            // c2 = the handle tables (DMSH_C2_*), the values being the NVN handles the game gave at bind time; positions read outside the tables are registered at packaging time and reported a failure at load time
            int bank = b->kind == NVN_RB_DRV2 ? 2 : 0;
            if (!sh->rf.drv_read[bank]) { slots[aid] = zero_bank_gpu(); USE(zero_bank(), MTLResourceUsageRead); }
            else if (bank == 0 && nvn_stage != 5 && !sh->mesh_kind) {
                __unsafe_unretained id<MTLBuffer> db;
                slots[aid] = drv0_buf_u(nvn_stage, &db, &drv0_cpu);
                USE(db, MTLResourceUsageRead);
            } else if (bank == 0 && nvn_stage == 5 && !g_dispatch_ind) {
                __unsafe_unretained id<MTLBuffer> db;
                slots[aid] = drv0_cs_buf_u(&db);
                USE(db, MTLResourceUsageRead);
            } else if (bank == 2) {
                __unsafe_unretained id<MTLBuffer> db;
                slots[aid] = drv2_buf_u(nvn_stage, sh->rf.dyn, sh->rf.pool, &db);
                USE(db, MTLResourceUsageRead);
            } else {
                __unsafe_unretained id<MTLBuffer> db; uint64_t dgpu; size_t doff; uint8_t *d;
                if (bank == 0 && sh->mesh_kind == 2 && g_mtk_c0_cpu) {
                    db = (__bridge id<MTLBuffer>)g_mtk_c0_buf; dgpu = g_mtk_c0_gpu; d = g_mtk_c0_cpu; doff = 0;
                    memset(d, 0, DMSH_C0_MESH_DIM);
                    memset(d + DMSH_C0_MESH_DIM + 12, 0, DMSH_DRV_SIZE - DMSH_C0_MESH_DIM - 12);
                } else {
                    arena_at at = arena_take_u(DMSH_DRV_SIZE, &db); doff = at.off; d = at.cpu; dgpu = at.gpu; memset(d, 0, DMSH_DRV_SIZE);
                }
                if (bank == 0) {
                    int base = c0_ssbo_base(nvn_stage, sh->mesh_kind);
                    if (base < 0) RED_ONCE(198, "stage %d shader reads driver segment c0; the storage buffer table base was never measured", nvn_stage);
                    else for (int r = 0; r < DMSH_C0_SSBO_SLOTS; r++) { uint64_t a = S.ssbo[nvn_stage][r].addr; uint32_t n = (uint32_t)S.ssbo[nvn_stage][r].size; memcpy(d + base + DMSH_C0_ROW * r, &a, 8); memcpy(d + base + DMSH_C0_ROW * r + 8, &n, 4); }
                    // Compute also has the dispatch size at 0x200 (x, y, z) and the uniform buffer table at 0x210 + 16 r (address 64 bits, size 32 bits), ending where the storage buffer table
                    // starts (0x310). Measured on Link's Awakening's light culling (light_culling_compute.bfsha): tile index = workgroup y × c0[0x200] + workgroup x, and c0[0x280] is
                    // the address of uniform buffer 7 (the light parameters, 144 bytes per light); Breath of the Wild's compute shaders read 0x280 / 0x290 / 0x2d0 of the same table
                    // Graphics stages: 0x610, right after the pixel stage's storage buffer table, holds the largest point size, to which GLSLC clamps a shader-written
                    // gl_PointSize (Super Mario Odyssey's agl point sprites, alPointSpriteShader: gl_PointSize = min(size attribute, c0[0x610])). It is not SetPointSize: the game
                    // sets that to 1 and sizes its sprites itself (the fog splats ask for 3-18 px). Left at 0, every sprite had size 0, so the splats that push the Cap Kingdom
                    // fog aside never reached its velocity fields and the fog did not part around Mario. 2047 is Maxwell's point size limit (Metal clamps to its own)
                    if (nvn_stage != 5) { const float max_point = 2047.0f; memcpy(d + DMSH_C0_POINT_SIZE, &max_point, 4); }
                    // Graphics stages: 0x644 holds the draw's base instance. Maxwell's instance ID leaves it out (GL's gl_InstanceID), and GLSLC adds this word where a shader needs the
                    // absolute instance (gl_InstanceID + gl_BaseInstance): Pokémon Legends: Z-A's occlusion boxes (a793f436dcabd350, one box per draw at base instance 61, 62, …) pick their
                    // transform this way, and 1,550 reads in 793 of its vertex shaders. Left at 0, every box was box 0: all six queries came back empty, and the game, taking its characters for
                    // hidden, posed their legs straight back from the hips. 0x640 (read by 58 shaders, added to the vertex ID) stays 0: what the driver puts there is not established
                    if (nvn_stage != 5) memcpy(d + DMSH_C0_BASE_INSTANCE, &g_draw_binst, 4);
                    if (nvn_stage == 1) c0_sample_rows(d, g_pass.samples, dm_sdk_ounce());
                    if (nvn_stage == 5) {
                        memcpy(d + DMSH_C0_DISPATCH, g_dispatch_dim, 12); g_c0_dim_buf = db; g_c0_dim_off = doff + DMSH_C0_DISPATCH;
                        // NVN2 compute also reads them below its per-shader layout: a light culling shader's cluster is (z * c0[8] + y) * c0[4] + x, and at zero every cluster of a column wrote the same entry
                        if (dm_sdk_ounce()) memcpy(d + DMSH_C0_DISPATCH_NVN2, g_dispatch_dim, 12);
                    }
                    if ((nvn_stage == 3 || nvn_stage == 4) && sh->mesh_kind && dm_sdk_ounce() && !g_mtk_c0_cpu) memcpy(d + DMSH_C0_MESH_DIM, g_mtk_dim, 12);
                    // Compute's uniform slots at 0x210 + 16 r (address 64 bits, size 32 bits). NVN2's compute shaders read a slot through its first 8 bytes as a bindless constant buffer
                    // handle too (cx[UR], InstEmitAmpere.cs ABindlessConstant), which NVN2's driver writes there in the hardware's layout (ucb_handle); NVN's read the address itself
                    // (Link's Awakening's c0[0x280]). NVN2's graphics stages read their entries from the push blocks' banks (InstEmitAmpere.cs APushBlock).
                    int ounce = dm_sdk_ounce();
                    if (nvn_stage == 5) for (int r = 0; r < DMSH_C0_CS_UBO_SLOTS; r++) { uint64_t a = S.ubo[nvn_stage][r].addr; uint32_t n = (uint32_t)S.ubo[nvn_stage][r].size; if (ounce) a = ucb_handle(a, n); memcpy(d + DMSH_C0_CS_UBO + DMSH_C0_ROW * r, &a, 8); memcpy(d + DMSH_C0_CS_UBO + DMSH_C0_ROW * r + 8, &n, 4); }
                    if (ounce) for (int r = 0; r < DMSH_C0_AS_SLOTS; r++) { uint64_t a = S.acceleration[nvn_stage][r]; memcpy(d + DMSH_C0_AS + 8 * r, &a, 8); }
                    if (nvn_stage != 5 && !sh->mesh_kind) drv0_cpu = d;
                } else {
                    // A shader with proven c2-only dynamic slot arrays (TEXD / SAMPD, DMSH_KIND_TEX_C2D) picks a table slot at run time and ORs a texture word with a sampler word into a handle,
                    // whose texture / sampler IDs index the arrays. For it the tables hold slot indices instead of handles (combined slot r → r | r << 20, separate texture slot r → r,
                    // sampler slot r → r << 20), and the arrays hold the bound slots, so the shader's own arithmetic picks the binding (Octopath Traveler 0: separate texture slots 0-10, samplers 0-4)
                    // Pool shaders index relative descriptors; shaders whose tables name host resources take the active bases, as do ordinary slot bindings.
                    const uint64_t *tx = S.tex[nvn_stage], *im = S.img[nvn_stage]; int dyn = sh->rf.dyn;
                    #define C2_HANDLE(h) ((uint32_t)(sh->rf.pool ? (h) : bound_handle(h)))
                    for (int r = 0; r < DMSH_C2_IMG_SLOTS; r++) { uint32_t ih = C2_HANDLE(im[r]); memcpy(d + DMSH_C2_IMG + DMSH_C2_ROW * r, &ih, 4); }
                    for (int r = 0; r < DMSH_C2_TEX_SLOTS; r++) {   // a combined slot past 31 is written when it is bound and the image slot it shares is not (Hades II binds texture slot 34, no image)
                        if (r >= 32 && (!tx[r] || (r - 32 < DMSH_C2_IMG_SLOTS && im[r - 32]))) continue;
                        uint32_t v = !dyn ? C2_HANDLE(tx[r]) : !(uint32_t)tx[r] ? 0 : (uint32_t)r | (uint32_t)r << 20; memcpy(d + DMSH_C2_TEX + DMSH_C2_ROW * r, &v, 4); }
                    for (int r = 0; r < DMSH_C2_SEP_SLOTS; r++) { uint64_t h = tx[NVN_SEPTEX_SLOT0 + r]; uint32_t v = !dyn ? C2_HANDLE(h) : h ? (uint32_t)r : 0; memcpy(d + DMSH_C2_SEPTEX + DMSH_C2_ROW * r, &v, 4); }
                    for (int r = 0; r < DMSH_C2_SEP_SLOTS; r++) { uint64_t h = S.samp[nvn_stage][r]; uint32_t v = !dyn ? C2_HANDLE(h) : h ? (uint32_t)r << 20 : 0; memcpy(d + DMSH_C2_SAMP + DMSH_C2_ROW * r, &v, 4); }
                    #undef C2_HANDLE
                }
                slots[aid] = dgpu;
                USE(db, MTLResourceUsageRead);
            }
        } else if (b->kind == NVN_RB_BORDER) continue;   // filled below, once every twin has been seen
        else RED_ONCE(46, "binding kind %d not implemented", b->kind);
    }
    if (sh->rf.border) {   // the border colour block: all zero (the shared zero bank) unless a twin corrects, then its mask and factors (dmsh_abi.h DMSH_BORDER_*)
        int reg = 0, aid = sh->rf.b[sh->rf.border - 1].aid;
        if (!bmask) { slots[aid] = zero_bank_gpu(); USE(zero_bank(), MTLResourceUsageRead); }
        else {
            int n = 32 - __builtin_clz(bmask); __unsafe_unretained id<MTLBuffer> db; arena_at at = arena_take_u(DMSH_BORDER_K + 16 * n, &db); uint8_t *d = at.cpu;
            memset(d, 0, DMSH_BORDER_K); memcpy(d, &bmask, 4); memcpy(d + DMSH_BORDER_K, bk, 16 * n);
            slots[aid] = at.gpu; USE(db, MTLResourceUsageRead);
            if (bl) PD("B %llu st%d border mask=%#x", g_stat_pass, nvn_stage, bmask);
        }
    }
    #undef USE
    if (need_rmu) os_unfair_lock_unlock(&g_rmu);
    if (__builtin_expect(sblen_skip && atomic_load_explicit(&sh->sb_live, memory_order_relaxed) != 0, 0))
        return encode_args_slow(en, sh, nvn_stage, metal_vertex, rt, arg_len, render_binding);
    if (render_binding && (id)g_enc != en) return 0;
    args_check_addresses(&sh->rf, slots, arg_len, nvn_stage);
    if (gmem_aid >= 0) gmem_slot_note(slots + gmem_aid, gml_taken ? (__bridge void *)g_gml_last : NULL);   // the arena's own CPU address (no contents message: see ubo_read)
    bind_args(en, nvn_stage, metal_vertex, ab, block.gpu, block.off, sh->rf.abi);
    sh->ab_buf = ab; sh->ab_cpu = block.cpu; sh->ab_gpu = block.gpu; sh->ab_off = block.off; sh->ab_pass = g_pass.serial; sh->ab_epoch = g_arena_epoch; sh->ab_ubs_gen = g_ubs_gen; sh->ab_cbgen = g_cbgen; sh->ab_push_gen = g_push_gen[nvn_stage == 5]; sh->ab_binst = g_draw_binst; sh->ab_pgen = g_psnap_gen;
    sh->ab_gen = g_args_gen[nvn_stage]; sh->ab_bind_gen = g_args_bind_gen[nvn_stage]; sh->ab_other_gen = g_args_other_gen[nvn_stage]; sh->ab_tgen = g_tex_gen[nvn_stage]; sh->ab_sgen = g_samp_gen[nvn_stage]; sh->ab_sbgen = g_ssbo_gen[nvn_stage]; sh->ab_ugen = g_args_ugen[nvn_stage];
    sh->ab_asgen = g_as_gen[nvn_stage]; sh->ab_igen = g_img_gen[nvn_stage];
    if (nvn_stage == 5) memcpy(sh->ab_cs_dim, g_dispatch_dim, 12);
    sh->ab_drv0_samples = (uint8_t)g_pass.samples;
    sh->ab_cbs_gen = g_cbsize_gen[nvn_stage]; sh->ab_cbs_epoch = g_arena_epoch;
    sh->ab_mtk_c0_gpu = (sh->rf.drv_read[0] && sh->mesh_kind == 2 && g_mtk_c0_cpu && dm_sdk_ounce()) ? g_mtk_c0_gpu : 0;
    memcpy(sh->ab_mtk_dim, g_mtk_dim, sizeof sh->ab_mtk_dim);
    sh->ab_sblen_cpu = sblen; sh->ab_sblen_epoch = sblen ? g_arena_epoch : 0; sh->ab_sblen_skipped = (uint8_t)sblen_skip;
    sh->ab_sbuf_epoch = has_sparse_buf ? sbuf_epoch : 0;
    sh->ab_sbuf_gen = g_args_sparse_seen;
    sh->ab_used_sbq = (uint8_t)used_sbq;
    if (sbufu_rw_n || sbufp_rw_n) {
        sh_ab_rw *rw = sh_ab_rw_ensure(sh);
        if (rw) {
            sh->ab_sbufu_rw_n = (uint8_t)sbufu_rw_n;
            for (int i = 0; i < sbufu_rw_n; i++) { rw->sbufu_addr[i] = sbufu_rw_addr[i]; rw->sbufu_len[i] = sbufu_rw_len[i]; }
            sh->ab_sbufp_rw_n = (uint8_t)sbufp_rw_n; sh->ab_sbufp_rw_over = (uint8_t)sbufp_rw_over;
            for (int i = 0; i < sbufp_rw_n; i++) { rw->sbufp_reg[i] = sbufp_rw_reg[i]; rw->sbufp_addr[i] = sbufp_rw_addr[i]; rw->sbufp_len[i] = sbufp_rw_len[i]; }
        } else {
            sh->ab_sbufu_rw_n = 0; sh->ab_sbufp_rw_n = 0; sh->ab_sbufp_rw_over = 1;
        }
    } else {
        sh->ab_sbufu_rw_n = 0; sh->ab_sbufp_rw_n = 0; sh->ab_sbufp_rw_over = (uint8_t)sbufp_rw_over;
    }
    sh->ab_drv0_cpu = drv0_cpu; sh->ab_drv0_epoch = drv0_cpu ? g_arena_epoch : 0;
    sh->ab_hu_dgen = g_hu_gen;
    sh->ab_hu_pgen = pgen;
    if (nvn_stage != NVN_RT_RESOURCE_STAGE && !g_sbw_over && !g_pend_over && !g_res_check_on && args_cbuf_only(sh) && sh->ab_hu_mask) {
        if (!sh->ab_hu_ok) ab_hu_snap_build(sh);
        if (sh->ab_hu_ok == 1 && sh->ab_hu_snap) {
            sh_hu_snap *sp = sh->ab_hu_snap;
            int ok = 1;
            for (unsigned m = sh->ab_hu_mask; m; m &= m - 1) {
                int r = __builtin_ctz(m);
                if (!(urc.probed & (1u << r))) { urc.probed |= (uint16_t)(1u << r); urc.base[r] = ubo_rc_base(nvn_stage, r, &urc.sz[r]); }
                if (!urc.base[r]) { ok = 0; break; }
            }
            for (int k = 0; ok && k < sp->n; k++) ok = hu_bind_word(&sh->rf.b[sp->bix[k]], urc.base, urc.sz, &sp->val[k]);
            if (ok) {
                sp->stage = (uint8_t)nvn_stage; sp->first_ugen = g_args_ugen[nvn_stage];
                sp->id = ++g_hu_snap_id; sp->tb2_gen = atomic_load_explicit(&g_tb2_retire_gen, memory_order_relaxed);
                sp->match_ugen = 0; sp->match_res = 0; sp->valid = 1;
            } else sp->valid = 0;
        }
    } else if (sh->ab_hu_snap) {
        sh->ab_hu_snap->valid = 0;
    }
    g_args_wrote[nvn_stage] = g_args_seq;
    g_stat_args_enc++;
    return 1;
}
static id<MTLBuffer> g_quad_ib; static uint64_t g_quad_gpu;
static id<MTLBuffer> g_fan_ib; static uint64_t g_fan_gpu;   // non-indexed triangle fans: shared indices (0, i, i+1), base vertex = first
#define SHARED_IB_N 65536   // quads / fan triangles the shared index buffers cover
static void quad_ib_make(void) {   // Quads: shared indices 0,1,2,0,2,3
    if (g_quad_ib) return;
    uint32_t n = SHARED_IB_N; uint32_t *ix = malloc(n * 6 * 4);
    for (uint32_t q = 0; q < n; q++) { uint32_t b = q * 4; uint32_t v[6] = {b, b + 1, b + 2, b, b + 2, b + 3}; memcpy(ix + q * 6, v, 24); }
    g_quad_ib = [g_dev newBufferWithBytes:ix length:n * 24 options:MTLResourceStorageModeShared]; g_quad_gpu = g_quad_ib.gpuAddress; res_add(g_quad_ib); free(ix);
}
static void fan_ib_make(void) {
    if (g_fan_ib) return;
    uint32_t n = SHARED_IB_N; uint32_t *ix = malloc(n * 12);
    for (uint32_t i = 0; i < n; i++) { uint32_t v[3] = {0, i + 1, i + 2}; memcpy(ix + i * 3, v, 12); }
    g_fan_ib = [g_dev newBufferWithBytes:ix length:n * 12 options:MTLResourceStorageModeShared]; g_fan_gpu = g_fan_ib.gpuAddress; res_add(g_fan_ib); free(ix);
}
static id<MTL4RenderCommandEncoder> rp_begin(void);
