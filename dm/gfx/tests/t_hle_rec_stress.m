// HLE NVN hot-path stress & correctness suite (hle_nvn.c):
//   1. Multi-threaded concurrent nvnCommandBufferBeginRecording + tight draw/bind loops (4 threads x 400 recordings x 32 draws):
//      verifies globally unique cmd_t.rec_id, clean linear expansion (nvn_rec_linear -> OP_END), exact draw counts, and Metal 4 replay.
//   2. nvnMemoryPoolFlushMappedRange (ft_flush hash hit/dirty + non-texture fl_add span merge + pool finalize & address reuse invalidation).
//   3. Pure-leaf NVN getters & state setters/getters round-trip (Buffer, Texture, Blend, Color, ChannelMask, DepthStencil, Multisample, Polygon, VAttrib, VStream).
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#include <pthread.h>

void *front_metal_layer(void) { return NULL; }
void crash_install(void);
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
#define P(name) ((NVNT_##name)proc(#name))
#ifndef NVN_TRUE
#define NVN_TRUE 1
#define NVN_FALSE 0
#endif

static PFNNVNDEVICEGETPROCADDRESSPROC gpa;
static NVNdevice g_nvn_dev;
static void *proc(const char *n) {
    void *p = (void *)gpa(&g_nvn_dev, n);
    if (!p) { fprintf(stderr, "FAIL: lookup %s\n", n); exit(1); }
    return p;
}

// ---------- 1. Multi-threaded concurrent recording stress ----------
enum { NTHREADS = 4, NRECS = 400, NDRAWS = 32 };
typedef struct {
    int tid;
    uint64_t rec_ids[NRECS];
    NVNcommandHandle last_handle;
    int bad_linear, bad_draws;
    double elapsed_ms;
    NVNmemoryPool *pool;
    NVNprogram *prog;
    NVNbuffer *vbuf, *ibuf, *ubuf;
    uint8_t *cmd_mem, *ctl_mem;
    NVNcommandBuffer cb;
} rec_worker_t;

static void *rec_worker_fn(void *arg) {
    rec_worker_t *w = arg;
    NVNblendState bs; P(nvnBlendStateSetDefaults)(&bs);
    NVNcolorState cs; P(nvnColorStateSetDefaults)(&cs);
    NVNdepthStencilState ds; P(nvnDepthStencilStateSetDefaults)(&ds);
    NVNpolygonState ps; P(nvnPolygonStateSetDefaults)(&ps);
    NVNbufferAddress va = P(nvnBufferGetAddress)(w->vbuf);
    NVNbufferAddress ia = P(nvnBufferGetAddress)(w->ibuf);
    NVNbufferAddress ua = P(nvnBufferGetAddress)(w->ubuf);

    uint64_t t0 = bp_now();
    for (int r = 0; r < NRECS; r++) {
        // Reset command/control ring on each iteration before the last one (keep last_handle intact for replay)
        P(nvnCommandBufferAddCommandMemory)(&w->cb, w->pool, (ptrdiff_t)((size_t)w->tid * 512 * 1024), 256 * 1024);
        P(nvnCommandBufferAddControlMemory)(&w->cb, w->ctl_mem, 64 * 1024);
        P(nvnCommandBufferBeginRecording)(&w->cb);
        w->rec_ids[r] = ((const cmd_t *)&w->cb)->rec_id;
        P(nvnCommandBufferBindProgram)(&w->cb, w->prog, NVN_SHADER_STAGE_VERTEX_BIT | NVN_SHADER_STAGE_FRAGMENT_BIT);
        P(nvnCommandBufferBindBlendState)(&w->cb, &bs);
        P(nvnCommandBufferBindColorState)(&w->cb, &cs);
        P(nvnCommandBufferBindDepthStencilState)(&w->cb, &ds);
        P(nvnCommandBufferBindPolygonState)(&w->cb, &ps);
        for (int d = 0; d < NDRAWS; d++) {
            P(nvnCommandBufferSetScissor)(&w->cb, 0, 0, 8, 8);
            P(nvnCommandBufferBindUniformBuffer)(&w->cb, NVN_SHADER_STAGE_FRAGMENT, 0, ua + (uint64_t)((d & 3) * 256), 256);
            P(nvnCommandBufferBindVertexBuffer)(&w->cb, 0, va, 256);
            if (d & 1) P(nvnCommandBufferDrawElements)(&w->cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_SHORT, 3, ia);
            else       P(nvnCommandBufferDrawArrays)(&w->cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        }
        NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&w->cb);
        w->last_handle = h;
        // Validate linear expansion on every 50th recording + final recording
        if (r == NRECS - 1 || (r % 50) == 0) {
            size_t len = 0;
            uint8_t *lin = nvn_rec_linear((uint64_t)h, &len);
            if (!lin || len < sizeof(op_hdr)) { w->bad_linear++; free(lin); continue; }
            int draws = 0, ended = 0;
            size_t off = 0;
            while (off + sizeof(op_hdr) <= len) {
                op_hdr oh; memcpy(&oh, lin + off, sizeof oh);
                if (oh.size < sizeof(op_hdr) || off + oh.size > len) { w->bad_linear++; break; }
                if (oh.op == OP_DRAW || oh.op == OP_DRAW_IDX) draws++;
                if (oh.op == OP_END) { ended = 1; break; }
                off += oh.size;
            }
            if (!ended) w->bad_linear++;
            if (draws != NDRAWS) w->bad_draws++;
            free(lin);
        }
    }
    w->elapsed_ms = (bp_now() - t0) / 1e6;
    return NULL;
}

static int cmp_u64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

static void test_concurrent_recording(void) {
    void *mem = NULL;
    if (posix_memalign(&mem, 16384, 4 * 1024 * 1024)) abort();
    memset(mem, 0, 4 * 1024 * 1024);
    NVNmemoryPoolBuilder pb; NVNmemoryPool pool;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, 4 * 1024 * 1024);
    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "recording pool initializes");

    // Create vertex/index/uniform buffers in the last 1 MiB of pool
    NVNbufferBuilder bb; NVNbuffer vbuf, ibuf, ubuf;
    P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &g_nvn_dev);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, 3 * 1024 * 1024 + 0x0000, 4096); P(nvnBufferInitialize)(&vbuf, &bb);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, 3 * 1024 * 1024 + 0x1000, 4096); P(nvnBufferInitialize)(&ibuf, &bb);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, 3 * 1024 * 1024 + 0x2000, 4096); P(nvnBufferInitialize)(&ubuf, &bb);
    uint16_t idx[3] = {0, 1, 2};
    memcpy((uint8_t *)mem + 3 * 1024 * 1024 + 0x1000, idx, sizeof idx);

    // Build a minimal real Metal shader program so we can also replay one recorded handle on Metal 4
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "vertex float4 vs(uint n [[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[n],0.5,1); }\n"
         "fragment float4 fs() { return float4(0.25, 0.75, 0.5, 1.0); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "recording replay shader compiles");
    NVNprogram prog; memset(&prog, 0, sizeof prog);
    ((prog_t *)&prog)->magic = MAGIC('P', 'R', 'O', 'G');
    ((prog_t *)&prog)->serial = 965001;
    NvProg *np = [NvProg new];
    np->sh[0] = [NvShader new]; np->sh[0]->fn = [lib newFunctionWithName:@"vs"]; np->sh[0]->stage = 0;
    np->sh[1] = [NvShader new]; np->sh[1]->fn = [lib newFunctionWithName:@"fs"]; np->sh[1]->stage = 1;
    np->sh[1]->rf.color_known = 1; np->sh[1]->rf.color_mask = 1;
    serial_put(((prog_t *)&prog)->serial, np);

    rec_worker_t w[NTHREADS];
    pthread_t th[NTHREADS];
    for (int i = 0; i < NTHREADS; i++) {
        memset(&w[i], 0, sizeof w[i]);
        w[i].tid = i; w[i].pool = &pool; w[i].prog = &prog;
        w[i].vbuf = &vbuf; w[i].ibuf = &ibuf; w[i].ubuf = &ubuf;
        w[i].ctl_mem = malloc(64 * 1024);
        CHECK(P(nvnCommandBufferInitialize)(&w[i].cb, &g_nvn_dev), "worker command buffer initializes");
        pthread_create(&th[i], NULL, rec_worker_fn, &w[i]);
    }
    uint64_t all_ids[NTHREADS * NRECS];
    int total_bad_lin = 0, total_bad_draws = 0;
    double max_ms = 0;
    for (int i = 0; i < NTHREADS; i++) {
        pthread_join(th[i], NULL);
        memcpy(all_ids + i * NRECS, w[i].rec_ids, sizeof w[i].rec_ids);
        total_bad_lin += w[i].bad_linear;
        total_bad_draws += w[i].bad_draws;
        if (w[i].elapsed_ms > max_ms) max_ms = w[i].elapsed_ms;
    }
    qsort(all_ids, NTHREADS * NRECS, sizeof(uint64_t), cmp_u64);
    int dup_ids = 0, zero_ids = 0;
    for (int i = 0; i < NTHREADS * NRECS; i++) {
        if (all_ids[i] == 0) zero_ids++;
        if (i > 0 && all_ids[i] == all_ids[i - 1]) dup_ids++;
    }
    double total_draws = (double)(NTHREADS * NRECS * NDRAWS);
    printf("  concurrent recording: %d threads x %d recs x %d draws = %.0f draws in %.2f ms (%.1f ns/draw agg)\n",
           NTHREADS, NRECS, NDRAWS, total_draws, max_ms, (max_ms * 1e6) / total_draws);
    CHECK(zero_ids == 0 && dup_ids == 0, "all concurrent nvnCommandBufferBeginRecording rec_ids are non-zero and globally unique");
    CHECK(total_bad_lin == 0 && total_bad_draws == 0, "all expanded recordings terminate cleanly in OP_END with exact draw count");

    // Replay worker 0's final handle on real Metal 4 into a render target and verify pixel output
    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 965010, .off = 965010ull << 20};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&rt.d, &rt.L);
    mtl_tex_init(&rt);
    uint8_t *lin = nvn_rec_linear((uint64_t)w[0].last_handle, NULL);
    CHECK(lin != NULL, "final handle linearizes for Metal 4 replay");
    if (lin) {
        state_reset(); memset(&R, 0, sizeof R);
        R.rt = (p_set_rt){.n = 1, .color = {&rt}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 8; S.vp[0][3] = 8; S.dr[0] = 0; S.dr[1] = 1;
        mtl_sub_begin();
        mtl_exec(lin);
        rp_end();
        id<MTLBuffer> rb = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
        res_add(rb); res_commit();
        enc_b_copy_texture_buffer(blit(), tex_mtl(&rt), 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), rb, 0, 256, 2048);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "replayed concurrent recording completes cleanly on Metal 4");
        const uint8_t *px = rb.contents;
        CHECK(abs((int)px[0] - 64) <= 1 && abs((int)px[1] - 191) <= 1 && abs((int)px[2] - 128) <= 1 && px[3] == 255,
              "replayed concurrent recording draws exact RGBA pixels");
        res_remove(rb);
        free(lin);
    }
    mtl_tex_release(&rt);
    for (int i = 0; i < NTHREADS; i++) { P(nvnCommandBufferFinalize)(&w[i].cb); free(w[i].ctl_mem); }
    P(nvnBufferFinalize)(&vbuf); P(nvnBufferFinalize)(&ibuf); P(nvnBufferFinalize)(&ubuf);
    P(nvnMemoryPoolFinalize)(&pool);
    free(mem);
}

// ---------- 2. nvnMemoryPoolFlushMappedRange (ft_flush + fl_add TLS cache + pool destroy/reuse invalidation) ----------
static void test_flush_mapped_range(void) {
    const size_t PSZ = 4 * 1024 * 1024;
    void *mem = NULL;
    if (posix_memalign(&mem, 16384, PSZ)) abort();
    memset(mem, 0x11, PSZ);

    NVNmemoryPoolBuilder pb; NVNmemoryPool pool;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, PSZ);
    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "flush test pool initializes");

    // Texture at offset 0 (registers in ft_add); non-texture buffer region at offset 1 MiB
    NVNtextureBuilder tb; NVNtexture tex;
    P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &g_nvn_dev);
    P(nvnTextureBuilderSetSize2D)(&tb, 64, 64); P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
    P(nvnTextureBuilderSetStorage)(&tb, &pool, 0);
    CHECK(P(nvnTextureInitialize)(&tex, &tb), "flush test texture initializes");
    const size_t tsz = (size_t)P(nvnTextureGetStorageSize)(&tex);
    CHECK(tsz > 0 && tsz <= 512 * 1024, "texture storage size is valid");

    // Repeated flushes over texture (unchanged, then mutated)
    for (int i = 0; i < 64; i++) P(nvnMemoryPoolFlushMappedRange)(&pool, 0, tsz);
    ((uint8_t *)mem)[128] ^= 0xff;
    P(nvnMemoryPoolFlushMappedRange)(&pool, 0, tsz);
    CHECK(nvn_flushed(mem, tsz), "texture range is recorded as flushed");

    // Repeated non-texture flushes (exercises fl_add TLS span cache hit + adjacent span merge)
    const ptrdiff_t boff = 1024 * 1024;
    for (int i = 0; i < 200; i++) P(nvnMemoryPoolFlushMappedRange)(&pool, boff, 4096);
    P(nvnMemoryPoolFlushMappedRange)(&pool, boff + 4096, 4096);
    CHECK(nvn_flushed((const uint8_t *)mem + boff, 8192), "adjacent non-texture flushes merge cleanly in fl_add");
    CHECK(!nvn_flushed((const uint8_t *)mem + 2 * 1024 * 1024, 4096), "untouched pool offset is not falsely marked flushed");

    // Destroy pool and re-initialize a brand-new pool at the EXACT same backing address (tests TLS cache invalidation)
    P(nvnTextureFinalize)(&tex);
    P(nvnMemoryPoolFinalize)(&pool);

    NVNmemoryPool pool2;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, PSZ);
    CHECK(P(nvnMemoryPoolInitialize)(&pool2, &pb), "reused-address pool initializes");
    CHECK(!nvn_flushed((const uint8_t *)mem + boff, 4096), "pool finalize invalidates stale flushed spans / TLS cache before reuse");
    P(nvnMemoryPoolFlushMappedRange)(&pool2, boff, 4096);
    CHECK(nvn_flushed((const uint8_t *)mem + boff, 4096), "new flush after pool reuse records properly");
    P(nvnMemoryPoolFinalize)(&pool2);
    free(mem);
}

// ---------- 3. Pure-leaf NVN getters & state setters/getters round-trip ----------
static void test_leaf_getters_setters(void) {
    void *mem = NULL;
    if (posix_memalign(&mem, 16384, 512 * 1024)) abort();
    memset(mem, 0, 512 * 1024);
    NVNmemoryPoolBuilder pb; NVNmemoryPool pool;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, 512 * 1024);
    P(nvnMemoryPoolInitialize)(&pool, &pb);

    // Buffer getters
    NVNbufferBuilder bb; NVNbuffer buf;
    P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &g_nvn_dev);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, 4096, 16384);
    CHECK(P(nvnBufferInitialize)(&buf, &bb), "leaf buffer initializes");
    CHECK(P(nvnBufferGetMemoryPool)(&buf) == &pool, "nvnBufferGetMemoryPool matches");
    CHECK(P(nvnBufferGetMemoryOffset)(&buf) == 4096, "nvnBufferGetMemoryOffset matches");
    CHECK(P(nvnBufferGetSize)(&buf) == 16384, "nvnBufferGetSize matches");
    CHECK(P(nvnBufferGetAddress)(&buf) == (NVNbufferAddress)((uint8_t *)mem + 4096), "nvnBufferGetAddress matches");
    CHECK(P(nvnBufferMap)(&buf) == (uint8_t *)mem + 4096, "nvnBufferMap matches");

    // Texture getters
    NVNtextureBuilder tb; NVNtexture tex;
    P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &g_nvn_dev);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
    P(nvnTextureBuilderSetSize2D)(&tb, 128, 64);
    P(nvnTextureBuilderSetLevels)(&tb, 3);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA16F);
    P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_IMAGE);
    P(nvnTextureBuilderSetStorage)(&tb, &pool, 65536);
    CHECK(P(nvnTextureInitialize)(&tex, &tb), "leaf texture initializes");
    CHECK(P(nvnTextureGetWidth)(&tex) == 128 && P(nvnTextureGetHeight)(&tex) == 64 && P(nvnTextureGetDepth)(&tex) == 1, "nvnTextureGetWidth/Height/Depth match");
    CHECK(P(nvnTextureGetLevels)(&tex) == 3 && P(nvnTextureGetSamples)(&tex) == 0, "nvnTextureGetLevels/Samples match");
    CHECK(P(nvnTextureGetFormat)(&tex) == NVN_FORMAT_RGBA16F && P(nvnTextureGetTarget)(&tex) == NVN_TEXTURE_TARGET_2D, "nvnTextureGetFormat/Target match");
    CHECK(P(nvnTextureGetFlags)(&tex) == NVN_TEXTURE_FLAGS_IMAGE && P(nvnTextureGetMemoryPool)(&tex) == &pool && P(nvnTextureGetMemoryOffset)(&tex) == 65536, "nvnTextureGetFlags/Pool/Offset match");
    CHECK(P(nvnTextureGetStorageSize)(&tex) > 0, "nvnTextureGetStorageSize > 0");

    // BlendState round-trip
    NVNblendState bs; P(nvnBlendStateSetDefaults)(&bs);
    P(nvnBlendStateSetBlendTarget)(&bs, 3);
    P(nvnBlendStateSetBlendFunc)(&bs, NVN_BLEND_FUNC_SRC_ALPHA, NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA, NVN_BLEND_FUNC_ONE, NVN_BLEND_FUNC_ZERO);
    P(nvnBlendStateSetBlendEquation)(&bs, NVN_BLEND_EQUATION_SUB, NVN_BLEND_EQUATION_MAX);
    NVNblendFunc sr, dr, sa, da; NVNblendEquation er, ea;
    P(nvnBlendStateGetBlendFunc)(&bs, &sr, &dr, &sa, &da);
    P(nvnBlendStateGetBlendEquation)(&bs, &er, &ea);
    CHECK(P(nvnBlendStateGetBlendTarget)(&bs) == 3 && sr == NVN_BLEND_FUNC_SRC_ALPHA && dr == NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA &&
          sa == NVN_BLEND_FUNC_ONE && da == NVN_BLEND_FUNC_ZERO && er == NVN_BLEND_EQUATION_SUB && ea == NVN_BLEND_EQUATION_MAX,
          "BlendState setters/getters round-trip exactly");

    // ColorState & ChannelMaskState round-trip
    NVNcolorState cs; P(nvnColorStateSetDefaults)(&cs);
    P(nvnColorStateSetBlendEnable)(&cs, 2, NVN_TRUE);
    P(nvnColorStateSetAlphaTest)(&cs, NVN_ALPHA_FUNC_GREATER);
    P(nvnColorStateSetLogicOp)(&cs, NVN_LOGIC_OP_XOR);
    CHECK(P(nvnColorStateGetBlendEnable)(&cs, 2) == NVN_TRUE && P(nvnColorStateGetBlendEnable)(&cs, 1) == NVN_FALSE &&
          P(nvnColorStateGetAlphaTest)(&cs) == NVN_ALPHA_FUNC_GREATER && P(nvnColorStateGetLogicOp)(&cs) == NVN_LOGIC_OP_XOR,
          "ColorState setters/getters round-trip exactly");

    NVNchannelMaskState cm; P(nvnChannelMaskStateSetDefaults)(&cm);
    P(nvnChannelMaskStateSetChannelMask)(&cm, 1, NVN_TRUE, NVN_FALSE, NVN_TRUE, NVN_FALSE);
    NVNboolean cr, cg, cb_, ca;
    P(nvnChannelMaskStateGetChannelMask)(&cm, 1, &cr, &cg, &cb_, &ca);
    CHECK(cr == NVN_TRUE && cg == NVN_FALSE && cb_ == NVN_TRUE && ca == NVN_FALSE, "ChannelMaskState round-trips exactly");

    // DepthStencilState round-trip
    NVNdepthStencilState ds; P(nvnDepthStencilStateSetDefaults)(&ds);
    P(nvnDepthStencilStateSetDepthTestEnable)(&ds, NVN_TRUE);
    P(nvnDepthStencilStateSetDepthWriteEnable)(&ds, NVN_TRUE);
    P(nvnDepthStencilStateSetDepthFunc)(&ds, NVN_DEPTH_FUNC_GEQUAL);
    P(nvnDepthStencilStateSetStencilTestEnable)(&ds, NVN_TRUE);
    P(nvnDepthStencilStateSetStencilFunc)(&ds, NVN_FACE_FRONT, NVN_STENCIL_FUNC_NOTEQUAL);
    P(nvnDepthStencilStateSetStencilOp)(&ds, NVN_FACE_BACK, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_INCR, NVN_STENCIL_OP_REPLACE);
    NVNstencilOp sf, szf, szp;
    P(nvnDepthStencilStateGetStencilOp)(&ds, NVN_FACE_BACK, &sf, &szf, &szp);
    CHECK(P(nvnDepthStencilStateGetDepthTestEnable)(&ds) == NVN_TRUE && P(nvnDepthStencilStateGetDepthWriteEnable)(&ds) == NVN_TRUE &&
          P(nvnDepthStencilStateGetDepthFunc)(&ds) == NVN_DEPTH_FUNC_GEQUAL && P(nvnDepthStencilStateGetStencilTestEnable)(&ds) == NVN_TRUE &&
          P(nvnDepthStencilStateGetStencilFunc)(&ds, NVN_FACE_FRONT) == NVN_STENCIL_FUNC_NOTEQUAL &&
          sf == NVN_STENCIL_OP_KEEP && szf == NVN_STENCIL_OP_INCR && szp == NVN_STENCIL_OP_REPLACE,
          "DepthStencilState setters/getters round-trip exactly");

    // MultisampleState & PolygonState round-trip
    NVNmultisampleState ms; P(nvnMultisampleStateSetDefaults)(&ms);
    P(nvnMultisampleStateSetMultisampleEnable)(&ms, NVN_FALSE);
    P(nvnMultisampleStateSetSamples)(&ms, 4);
    CHECK(P(nvnMultisampleStateGetMultisampleEnable)(&ms) == NVN_FALSE && P(nvnMultisampleStateGetSamples)(&ms) == 4,
          "MultisampleState setters/getters round-trip exactly");

    NVNpolygonState ps; P(nvnPolygonStateSetDefaults)(&ps);
    P(nvnPolygonStateSetCullFace)(&ps, NVN_FACE_BACK);
    P(nvnPolygonStateSetFrontFace)(&ps, NVN_FRONT_FACE_CW);
    P(nvnPolygonStateSetPolygonMode)(&ps, NVN_POLYGON_MODE_LINE);
    P(nvnPolygonStateSetPolygonOffsetEnables)(&ps, NVN_POLYGON_OFFSET_ENABLE_FILL);
    CHECK(P(nvnPolygonStateGetCullFace)(&ps) == NVN_FACE_BACK && P(nvnPolygonStateGetFrontFace)(&ps) == NVN_FRONT_FACE_CW &&
          P(nvnPolygonStateGetPolygonMode)(&ps) == NVN_POLYGON_MODE_LINE &&
          P(nvnPolygonStateGetPolygonOffsetEnables)(&ps) == NVN_POLYGON_OFFSET_ENABLE_FILL,
          "PolygonState setters/getters round-trip exactly");

    // VertexAttribState & VertexStreamState round-trip
    NVNvertexAttribState va; P(nvnVertexAttribStateSetDefaults)(&va);
    P(nvnVertexAttribStateSetFormat)(&va, NVN_FORMAT_RGB32F, 12);
    P(nvnVertexAttribStateSetStreamIndex)(&va, 3);
    NVNformat afmt = 0; ptrdiff_t aoff = 0;
    P(nvnVertexAttribStateGetFormat)(&va, &afmt, &aoff);
    CHECK(afmt == NVN_FORMAT_RGB32F && aoff == 12 && P(nvnVertexAttribStateGetStreamIndex)(&va) == 3,
          "VertexAttribState setters/getters round-trip exactly");

    NVNvertexStreamState vs; P(nvnVertexStreamStateSetDefaults)(&vs);
    P(nvnVertexStreamStateSetStride)(&vs, 48);
    P(nvnVertexStreamStateSetDivisor)(&vs, 2);
    CHECK(P(nvnVertexStreamStateGetStride)(&vs) == 48 && P(nvnVertexStreamStateGetDivisor)(&vs) == 2,
          "VertexStreamState setters/getters round-trip exactly");

    P(nvnTextureFinalize)(&tex);
    P(nvnBufferFinalize)(&buf);
    P(nvnMemoryPoolFinalize)(&pool);
    free(mem);
}

int main(void) { @autoreleasepool {
    crash_install();
    mtl_init();
    gpa = (PFNNVNDEVICEGETPROCADDRESSPROC)h_nvnBootstrapLoader("nvnDeviceGetProcAddress");
    CHECK(gpa != NULL, "nvnBootstrapLoader resolves nvnDeviceGetProcAddress");
    NVNdeviceBuilder db;
    P(nvnDeviceBuilderSetDefaults)(&db);
    CHECK(P(nvnDeviceInitialize)(&g_nvn_dev, &db), "NVN device initializes");

    test_concurrent_recording();
    test_flush_mapped_range();
    test_leaf_getters_setters();

    P(nvnDeviceFinalize)(&g_nvn_dev);
    mtl_drain();
    printf("t_hle_rec_stress: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
