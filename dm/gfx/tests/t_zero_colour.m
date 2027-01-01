// A new colour texture is zeroed in the upload batch by copies from the zero buffer in pieces of rows (tex_zero_fill), as depth is (t_zero_depth): the zero buffer stays at its 4 MB
// instead of growing to the largest texture zeroed and staying resident at that size (Ocarina of Time's reached 64 MB on the iPhone 17). Every byte of every level, layer and depth slice
// reads 0 afterwards, from a texture first filled with non-zero bytes
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

int main(void) { @autoreleasepool {
    mtl_init();
    id<MTLCommandQueue> queue = [g_dev newCommandQueue];
    struct { MTLTextureType type; MTLPixelFormat pf; unsigned w, h, depth, layers, levels, bpp, pieces; const char *label; } cases[] = {   // pieces: copies into level 0 of layer 0
        {MTLTextureType2D, MTLPixelFormatRGBA8Unorm, 4096, 4096, 1, 1, 1, 4, 16, "RGBA8 4096x4096 (64 MB)"},
        {MTLTextureType2D, MTLPixelFormatRGBA16Float, 2048, 1500, 1, 1, 2, 8, 6, "RGBA16F 2048x1500, two levels: the last piece is short"},
        {MTLTextureType2DArray, MTLPixelFormatR32Float, 1024, 1024, 1, 3, 3, 4, 1, "R32F 1024x1024, three layers, three levels"},
        {MTLTextureType3D, MTLPixelFormatRGBA8Unorm, 512, 512, 8, 1, 1, 4, 2, "RGBA8 3D 512x512x8: four depth slices per copy"},
        {MTLTextureType2D, MTLPixelFormatRGBA32Float, 16384, 70, 1, 1, 1, 16, 5, "RGBA32F 16384x70: 16 rows a piece"},
    };
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor new]; d.textureType = cases[i].type; d.pixelFormat = cases[i].pf; d.width = cases[i].w; d.height = cases[i].h;
        d.depth = cases[i].depth; d.arrayLength = cases[i].layers; d.mipmapLevelCount = cases[i].levels; d.storageMode = MTLStorageModePrivate;
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
        id<MTLTexture> base = [g_dev newTextureWithDescriptor:d];
        CHECK(base != nil, "synthetic colour texture allocates");
        if (!base) continue;
        size_t bpp = cases[i].bpp, img0 = (size_t)cases[i].w * cases[i].h * bpp;
        id<MTLBuffer> io = [g_dev newBufferWithLength:img0 options:MTLResourceStorageModeShared];
        memset(io.contents, 0x5a, img0);
        id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
        for (NSUInteger l = 0; l < base.mipmapLevelCount; l++) for (NSUInteger s = 0; s < base.arrayLength; s++) {
            NSUInteger w = MAX(base.width >> l, 1u), h = MAX(base.height >> l, 1u), z = MAX(base.depth >> l, 1u);
            for (NSUInteger k = 0; k < z; k++)
                [blit copyFromBuffer:io sourceOffset:0 sourceBytesPerRow:w * bpp sourceBytesPerImage:w * h * bpp sourceSize:MTLSizeMake(w, h, 1) toTexture:base destinationSlice:s destinationLevel:l destinationOrigin:MTLOriginMake(0, 0, k)];
        }
        [blit endEncoding]; [cb commit]; [cb waitUntilCompleted];
        CHECK(cb.status == MTLCommandBufferStatusCompleted, "the texture takes its non-zero bytes");
        res_add(base);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        tex_zero_fill(base);
        int pieces0 = 0; for (int k = 0; k < g_nup_blits; k++) pieces0 += g_up_blits[k].dst == base && g_up_blits[k].slice == 0 && g_up_blits[k].level == 0 && !g_up_blits[k].tsrc;
        CHECK(pieces0 == (int)cases[i].pieces, "level 0 of layer 0 is zeroed by the expected number of copies");
        mtl_sub_commit(); mtl_drain();
        CHECK(!mtl_last_commit_error(), "zero fill completes without GPU error");
        CHECK(zero_buf(1).length == (4u << 20), "the zero buffer stays at 4 MB");
        int clean = 1;
        for (NSUInteger l = 0; l < base.mipmapLevelCount; l++) for (NSUInteger s = 0; s < base.arrayLength; s++) {
            NSUInteger w = MAX(base.width >> l, 1u), h = MAX(base.height >> l, 1u), z = MAX(base.depth >> l, 1u);
            memset(io.contents, 0x5a, img0);
            for (NSUInteger k = 0; k < z && clean; k++) {
                cb = [queue commandBuffer]; blit = [cb blitCommandEncoder];
                [blit copyFromTexture:base sourceSlice:s sourceLevel:l sourceOrigin:MTLOriginMake(0, 0, k) sourceSize:MTLSizeMake(w, h, 1) toBuffer:io destinationOffset:0 destinationBytesPerRow:w * bpp destinationBytesPerImage:w * h * bpp];
                [blit endEncoding]; [cb commit]; [cb waitUntilCompleted];
                const uint8_t *b = io.contents; for (size_t j = 0; j < (size_t)w * h * bpp; j++) if (b[j]) { clean = 0; fprintf(stderr, "  level %lu layer %lu slice %lu: byte %zu not zero\n", (unsigned long)l, (unsigned long)s, (unsigned long)k, j); break; }
            }
        }
        CHECK(clean, cases[i].label);
        printf("case %u: %s: %d copies into level 0, %s\n", i, cases[i].label, pieces0, clean ? "PASS" : "FAIL");
        defer_obj_release(base);
    }

    // Pass-open load-clear and main-CB clear paths (tex_zero_fill_rt / tex_zero_main / zp_take / zp_close)
    {
        pool_t gpu_pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .size = 1u << 20};
        pool_t cpu_pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .size = 1u << 20};
        id<MTLBuffer> io = [g_dev newBufferWithLength:64 * 64 * 4 options:MTLResourceStorageModeShared];

        // 1. tex_zero_main on GPU-only 2D and multi-layer/multi-mip 2DArray (no upload batch)
        struct { MTLTextureType type; unsigned w, h, layers, levels; const char *label; } zm_cases[] = {
            {MTLTextureType2D, 64, 64, 1, 1, "tex_zero_main GPU-only 2D RGBA8"},
            {MTLTextureType2DArray, 64, 64, 3, 3, "tex_zero_main GPU-only 2DArray 3 layers x 3 mips"},
        };
        for (unsigned i = 0; i < sizeof zm_cases / sizeof *zm_cases; i++) {
            MTLTextureDescriptor *d = [MTLTextureDescriptor new];
            d.textureType = zm_cases[i].type; d.pixelFormat = MTLPixelFormatRGBA8Unorm;
            d.width = zm_cases[i].w; d.height = zm_cases[i].h; d.arrayLength = zm_cases[i].layers;
            d.mipmapLevelCount = zm_cases[i].levels; d.storageMode = MTLStorageModePrivate;
            d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
            CHECK(mt != nil, zm_cases[i].label);
            if (!mt) continue;
            memset(io.contents, 0x5a, 64 * 64 * 4);
            id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
            for (NSUInteger l = 0; l < mt.mipmapLevelCount; l++) for (NSUInteger s = 0; s < mt.arrayLength; s++) {
                NSUInteger w = MAX(mt.width >> l, 1u), h = MAX(mt.height >> l, 1u);
                [bl copyFromBuffer:io sourceOffset:0 sourceBytesPerRow:w * 4 sourceBytesPerImage:w * h * 4 sourceSize:MTLSizeMake(w, h, 1) toTexture:mt destinationSlice:s destinationLevel:l destinationOrigin:MTLOriginMake(0, 0, 0)];
            }
            [bl endEncoding]; [cb commit]; [cb waitUntilCompleted];
            res_add(mt);
            tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99701 + i, .pool = &gpu_pool};
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
            uint64_t zm0 = g_zm_main, zb0 = g_zm_batch;
            tex_zero_fill_rt(&t, mt);
            CHECK(g_zm_main == zm0 + 1 && g_zm_batch == zb0 && !g_up_cb && !g_nup_blits, "GPU-only RT clears on main CB without upload batch");
            mtl_sub_commit(); mtl_drain();
            CHECK(!mtl_last_commit_error(), "tex_zero_main completes without GPU error");
            int clean = 1;
            for (NSUInteger l = 0; l < mt.mipmapLevelCount && clean; l++) for (NSUInteger s = 0; s < mt.arrayLength && clean; s++) {
                NSUInteger w = MAX(mt.width >> l, 1u), h = MAX(mt.height >> l, 1u);
                memset(io.contents, 0x5a, w * h * 4);
                cb = [queue commandBuffer]; bl = [cb blitCommandEncoder];
                [bl copyFromTexture:mt sourceSlice:s sourceLevel:l sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(w, h, 1) toBuffer:io destinationOffset:0 destinationBytesPerRow:w * 4 destinationBytesPerImage:w * h * 4];
                [bl endEncoding]; [cb commit]; [cb waitUntilCompleted];
                const uint8_t *b = io.contents; for (size_t j = 0; j < w * h * 4; j++) if (b[j]) { clean = 0; break; }
            }
            CHECK(clean, zm_cases[i].label);
            defer_obj_release(mt);
        }

        // 2. Fallbacks: single-sample Depth32F, CPU_VISIBLE RT, and active local compute encoder on g_cb
        {
            MTLTextureDescriptor *dd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float width:64 height:64 mipmapped:NO];
            dd.storageMode = MTLStorageModePrivate; dd.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            id<MTLTexture> dt = [g_dev newTextureWithDescriptor:dd];
            MTLTextureDescriptor *cd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
            cd.storageMode = MTLStorageModePrivate; cd.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            id<MTLTexture> ct_cpu = [g_dev newTextureWithDescriptor:cd];
            id<MTLTexture> ct_enc = [g_dev newTextureWithDescriptor:cd];
            CHECK(dt && ct_cpu && ct_enc, "fallback test textures allocate");
            if (dt && ct_cpu && ct_enc) {
                res_add(dt); res_add(ct_cpu); res_add(ct_enc);
                tex_t td = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99710, .pool = &gpu_pool};
                tex_t tc = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99711, .pool = &cpu_pool};
                tex_t te = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99712, .pool = &gpu_pool};
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
                uint64_t zm0 = g_zm_main, zb0 = g_zm_batch;
                tex_zero_fill_rt(&td, dt);
                CHECK(g_zm_main == zm0 && g_zm_batch == zb0 + 1 && g_nup_blits > 0, "single-sample Depth32F stays on upload-batch row copies");
                tex_zero_fill_rt(&tc, ct_cpu);
                CHECK(g_zm_main == zm0 && g_zm_batch == zb0 + 2, "CPU-visible RT outside pass stays on upload batch");
                id<MTL4ComputeCommandEncoder> ce = enc_c_begin();
                CHECK(g_cb_enc == ce, "enc_c_begin tracks active g_cb encoder");
                tex_zero_fill_rt(&te, ct_enc);
                CHECK(g_zm_main == zm0 && g_zm_batch == zb0 + 3, "active non-blit g_cb encoder forces upload-batch fallback");
                enc_c_end(ce);
                CHECK(g_cb_enc == nil, "enc_c_end clears active g_cb encoder");
                mtl_sub_commit(); mtl_drain();
                CHECK(!mtl_last_commit_error(), "fallback clears complete without GPU error");
                defer_obj_release(dt); defer_obj_release(ct_cpu); defer_obj_release(ct_enc);
            }
        }

        // 3. Pass-open load-clear (rp_begin_ex_): new RT without game clear, with game clear, and with format-view upgrade
        {
            uint8_t *dummy = calloc(4, 0x10000u);
            gpu_pool.mem = dummy; gpu_pool.size = 4u * 0x10000u;
            for (int mode = 0; mode < 3; mode++) {
                tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99720 + (uint64_t)mode, .pool = &gpu_pool, .mem = dummy + (size_t)mode * 0x10000u, .off = (int64_t)mode * 0x10000};
                t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 1};
                mtl_tex_init(&t);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
                R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t;
                if (mode == 1) { R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 0, 1); }
                if (mode == 2) { R.rt.has_cview[0] = 1; R.rt.cview[0].set_format = 1; R.rt.cview[0].format = NVN_FORMAT_RGBA8_SRGB; }
                uint64_t zc0 = g_zp_cleared, zg0 = g_zp_game, zcp0 = g_zp_copied;
                CHECK(rp_begin_ex(0) != nil, "rp_begin_ex opens pass for new RT");
                CHECK(!g_up_cb && !g_nup_blits && g_zp_copied == zcp0, "pass-open RT zeroing opens no upload batch");
                if (mode == 1) CHECK(g_zp_game == zg0 + 1 && g_zp_cleared == zc0, "game clear supersedes pass-open zero");
                else CHECK(g_zp_cleared == zc0 + 1 && g_zp_game == zg0, "pass-open zero folds into load clear (including format-view upgrade)");
                rp_end(); mtl_sub_commit(); mtl_drain();
                CHECK(!mtl_last_commit_error(), "pass-open RT clear completes without GPU error");
                id<MTLTexture> mt = tex_get(t.serial);
                CHECK(mt != nil, "new RT registered after pass");
                if (mt) {
                    if (mt.parentTexture) mt = mt.parentTexture;
                    memset(io.contents, 0x5a, 16 * 16 * 4);
                    id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
                    [bl copyFromTexture:mt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(16, 16, 1) toBuffer:io destinationOffset:0 destinationBytesPerRow:16 * 4 destinationBytesPerImage:16 * 16 * 4];
                    [bl endEncoding]; [cb commit]; [cb waitUntilCompleted];
                    const uint8_t *b = io.contents; int ok = 1;
                    for (size_t j = 0; j < 16 * 16; j++) {
                        uint8_t wr = mode == 1 ? 255 : 0, wa = mode == 1 ? 255 : 0;
                        if (b[j * 4] != wr || b[j * 4 + 1] != 0 || b[j * 4 + 2] != 0 || b[j * 4 + 3] != wa) { ok = 0; break; }
                    }
                    CHECK(ok, mode == 0 ? "pass-open zeroed RT reads 0" : mode == 1 ? "game-cleared RT keeps clear color" : "upgraded pass-open RT reads 0");
                }
                mtl_tex_release(&t);
            }
            // Depth-only pass-open zeroing: takes depth plane without setting stencil clear or opening an upload batch
            {
                tex_t td = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99725, .pool = &gpu_pool, .mem = dummy + 3u * 0x10000u, .off = 3 * 0x10000};
                td.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_DEPTH32F, .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 1};
                mtl_tex_init(&td);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
                R.has_rt = 1; R.rt.depth = &td;
                uint64_t zc0 = g_zp_cleared;
                CHECK(rp_begin_ex(0) != nil, "rp_begin_ex opens pass for new depth-only RT");
                CHECK(g_zp_cleared == zc0 + 1 && !g_up_cb && !g_nup_blits && g_pass.hd && !g_pass.hs, "new depth-only RT zeroed by pass clear without stencil flag");
                rp_end(); mtl_sub_commit(); mtl_drain();
                CHECK(!mtl_last_commit_error(), "depth-only pass-open RT clear completes without GPU error");
                mtl_tex_release(&td);
            }
            free(dummy);
        }
    }

    printf("colour zero fill: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
