// agl_ndsr_vr_light.pck: the final network dispatch after the game's three SMAA passes.
// Recognize the actual programs, independent of the title. The key fixes the network,
// tile, colour conversion and weight layout. The SSBO stays on the GPU, in vr order.
// As with nvn_ndve.inc the translated shader runs while the pipeline is building.
typedef struct {
    const char *key, *fn;
    unsigned x, y, layers;
} ndsr_spec;
static const ndsr_spec k_ndsr[] = {
    {"9327ea56aafa15b9", "ndsr_light_r12_a",  48, 48, 6},
    {"8df148d58b7cbe8e", "ndsr_light_r12_b",  48, 48, 6},
    {"927ceaf3cf1be240", "ndsr_light_r43_a",  64, 64, 3},
    {"fa3033d05c0a41d6", "ndsr_light_r43_b",  64, 32, 3},
    {"48d00da84b3484df", "ndsr_light_r15_a",  48, 48, 6},
    {"aad7ea7e5c02f41d", "ndsr_light_r15_b",  48, 48, 6},
    {"6160882513197af3", "ndsr_light_r127_a", 48, 48, 6},
    {"b106afba1a18faa9", "ndsr_light_r127_b", 48, 48, 6},
    {"2f9bca45ef842a3b", "ndsr_light_r2_a",   48, 48, 6},
    {"04135bb812a0d66e", "ndsr_light_r2_b",   48, 48, 6},
    {"d8fffc05afaaa981", "ndsr_light_r24_a",  48, 48, 6},
    {"7c511cc23ff85d14", "ndsr_light_r24_b",  48, 48, 6},
    {"bdb298c6aa71a298", "ndsr_light_r3_a",   48, 48, 6},
    {"c8b20adc9d4978e0", "ndsr_light_r3_b",   48, 48, 6},
    {"d99fbeeb53d38847", "ndsr_light_r3_c",   48, 48, 6},
};
enum { NDSR_COUNT = sizeof k_ndsr / sizeof *k_ndsr };
static struct {
    _Atomic int state;
    id<MTLComputePipelineState> ps;
    uint64_t runs;
} g_ndsr[NDSR_COUNT];

static int ndsr_index(NvShader *cs) {
    if (!cs->ndsr) {
        cs->ndsr = -1;
        if (g_q4 && up_mfx_named(cs))
            for (int i = 0; i < NDSR_COUNT; i++)
                if (!strncmp(cs->key, k_ndsr[i].key, 16)) { cs->ndsr = (int8_t)(i + 1); break; }
    }
    return cs->ndsr - 1;
}

static void ndsr_prepare(int i) {
    int idle = 0;
    if (!atomic_compare_exchange_strong(&g_ndsr[i].state, &idle, 1)) return;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ @autoreleasepool {
        NSError *err = nil;
        id<MTLLibrary> lib = host_lib("ndsr_light", &err);
        id<MTLFunction> fn = [lib newFunctionWithName:@(k_ndsr[i].fn)];
        id<MTLComputePipelineState> ps = fn ? dev_cps(fn, &err) : nil;
        if (!ps || ps.threadExecutionWidth != 32 || ps.maxTotalThreadsPerThreadgroup < 512) {
            MLOG("[RED] NDSR: %s unavailable (%s), keeping the translated network", k_ndsr[i].fn, err ? err.localizedDescription.UTF8String : "unsupported pipeline");
            g_ndsr[i].state = -1;
            return;
        }
        g_ndsr[i].ps = ps;
        g_ndsr[i].state = 2;
    } });
}

// Diagnostics only. Every 120th dispatch writes a separate image and lets the
// translated program run normally. Compare immediately, before its image is reused.
static id<MTLTexture> g_ndsr_ref, g_ndsr_shadow;
static id<MTL4ArgumentTable> g_ndsr_at;
static id<MTLComputePipelineState> g_ndsr_cmp;

static void ndsr_compare(void) {
    if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    id<MTLBuffer> cnt = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
    if (!cnt) { g_ndsr_ref = nil; return; }
    res_add(cnt); res_commit();
    id<MTL4ComputeCommandEncoder> ce = enc_c_begin();
    [ce setArgumentTable:g_ndsr_at];
    [ce setComputePipelineState:g_ndsr_cmp];
    [g_ndsr_at setTexture:g_ndsr_ref.gpuResourceID atIndex:0];
    [g_ndsr_at setTexture:g_ndsr_shadow.gpuResourceID atIndex:1];
    at_addr(g_ndsr_at, cnt.gpuAddress, 1, "NDSR comparison", 0);
    NSUInteger w = g_ndsr_ref.width, h = g_ndsr_ref.height;
    [ce dispatchThreadgroups:MTLSizeMake((w+15)/16, (h+15)/16, 1) threadsPerThreadgroup:MTLSizeMake(16, 16, 1)];
    [ce barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    enc_c_end(ce);
    args_dirty_all();
    g_ndsr_ref = nil;
    [g_commit_blocks addObject:^{
        const uint32_t *v = cnt.contents;
        MLOG("NDSR check: %u of %lu pixels differ, %u by more than 1/255, maximum %u/1023", v[0], (unsigned long)(w*h), v[1], v[2]);
        res_remove(cnt);
    }];
}

static int ndsr_dispatch(NvShader *cs, const p_dispatch *dp, int i) {
    if (!g_ndsr[i].state) ndsr_prepare(i);
    if (g_ndsr[i].state != 2) return 0;
    const ndsr_spec *s = &k_ndsr[i];
    uint32_t p[29]; memcpy(p, S.push[1], sizeof p);
    if (dp->z != 1 || p[0] || p[1] || p[4] || p[5] || p[18] != s->x || p[19] != s->y ||
        !p[24] || !p[25] || p[6] != p[24] - 1 || p[7] != p[25] - 1 ||
        dp->x != p[6] / s->x + 1 || dp->y != p[7] / s->y + 1) return 0;
    const p_bind_buf *w = &S.ssbo[5][2];
    void *wb = NULL; uint64_t wo, gpu;
    if (!w->addr || w->size < s->layers * 2048 || !mtl_gpu_addr(w->addr, s->layers * 2048, &wb, &wo, &gpu) || (gpu & 1)) return 0;
    id<MTLTexture> in = ndve_tex(cs, NVN_RB_TEX, 0), out = ndve_tex(cs, NVN_RB_IMG, 1);
    if (!in || !out || in == out || !(out.usage & MTLTextureUsageShaderWrite) || in.textureType != MTLTextureType2D || out.textureType != MTLTextureType2D ||
        in.width != (NSUInteger)p[2] + 1 || in.height != (NSUInteger)p[3] + 1 || out.width != p[24] || out.height != p[25] ||
        (in.pixelFormat != MTLPixelFormatRGB9E5Float && in.pixelFormat != MTLPixelFormatRG11B10Float && in.pixelFormat != MTLPixelFormatRGBA16Float) ||
        (out.pixelFormat != MTLPixelFormatRG11B10Float && out.pixelFormat != MTLPixelFormatRGBA16Float && out.pixelFormat != MTLPixelFormatRGBA8Unorm)) return 0;
    id<MTL4ArgumentTable> at = g_ndsr_at;
    if (!at) {
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new];
        ad.maxTextureBindCount = ad.maxBufferBindCount = 2;
        at = g_ndsr_at = rec_table([g_dev newArgumentTableWithDescriptor:ad error:NULL]);
        if (!at) return 0;
    }
    if (ndsr_mode() == NDSR_CHECK) {
        if (g_ndsr[i].runs++ % 120) return 0;
        if (!g_ndsr_cmp) {
            NSError *err = nil;
            id<MTLFunction> cmp = [host_lib("ndve_engine", &err) newFunctionWithName:@"cmp_img"];
            if (!cmp || !(g_ndsr_cmp = dev_cps(cmp, &err))) return 0;
        }
        if (!g_ndsr_shadow || out.width != g_ndsr_shadow.width || out.height != g_ndsr_shadow.height || out.pixelFormat != g_ndsr_shadow.pixelFormat) {
            if (g_ndsr_shadow) defer_obj_release(g_ndsr_shadow);
            g_ndsr_shadow = ndve_shadow(out);
            if (!g_ndsr_shadow) return 0;
        }
        g_ndsr_ref = out;
        out = g_ndsr_shadow;
    }
    id<MTLBuffer> push;
    size_t off = arena_alloc(256, &push);
    memcpy((uint8_t *)push.contents + off, p, sizeof p);
    rp_end(); if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    id<MTL4ComputeCommandEncoder> ce = enc_c_begin();
    [ce setArgumentTable:at];
    [ce setComputePipelineState:g_ndsr[i].ps];
    at_addr(at, gpu, 0, "NDSR weights", 0);
    at_addr(at, push.gpuAddress + off, 1, "NDSR constants", 0);
    [at setTexture:in.gpuResourceID atIndex:0];
    [at setTexture:out.gpuResourceID atIndex:1];
    [ce dispatchThreadgroups:MTLSizeMake(dp->x, dp->y, 1) threadsPerThreadgroup:MTLSizeMake(512, 1, 1)];
    [ce barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    enc_c_end(ce);
    args_dirty_all();
    if (ndsr_mode() != NDSR_CHECK && !g_ndsr[i].runs++) MLOG("NDSR: %s, %ux%u to %ux%u, native Metal", s->fn, p[2]+1, p[3]+1, p[24], p[25]);
    return 1;
}
