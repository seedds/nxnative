// Submit-time and encode-time uniform snapshots (DM_NVN_UB_SNAP, issue #678):
// - single-copy GPU slabs preserve submit-time bytes across post-submit CPU overwrites (both OP_BIND_UBO_SMALL and compact OPC_UBO);
// - in-flight GPU writes (CopyBufferToBuffer / UpdateUniformBuffer) invalidate stale submit-time copies via ubwp_since;
// - same-submission updates (deferred/copy/SSBO) read the updated bytes, never a stale snapshot;
// - cross-submission WaitEvent (nq_pending_events) suppresses submit-time copies so CPU writes before nvnEventSignal are seen;
// - ubq table growth (>4,096 UBOs), slab pooling/trimming, ubwp/ubwp_wide watermark eviction, unchunked big_pool spans,
//   end-of-pool 256-byte zero-padding, ub_padded, and ubo_read all behave cleanly.
#include "game_profile.h"
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#define P(name) ((NVNT_##name)nvn_lookup(#name))

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failures;
#define CHECK(c, name) do { int ok_ = !!(c); checks++; failures += !ok_; printf("%s: %s\n", ok_ ? "PASS" : "FAIL", name); } while (0)
static void require(int ok, const char *name) { CHECK(ok, name); if (!ok) exit(2); }

enum {
    W = 8, H = 8, BYTES = W * H * 4, POOL_BYTES = 2 << 20,
    CMD_OFF = 0, CMD_LEN = 0x80000,
    TEX_A = 0x80000, OUTPUT = 0xa0000, EVENT = 0xa1000,
    UBO_A = 0xc0000, UBO_B = 0xc1000, UBO_SRC = 0xc2000,
};

static NVNdevice device;
static NVNqueue queue;
static NVNmemoryPool pool;
static NVNcommandBuffer cmd;
static NVNevent event;
static NVNtexture target;
static NVNprogram prog_ubo;
static uint8_t *memory;
static NVNbufferAddress output_addr;
static const NVNcopyRegion region = {0, 0, 0, W, H, 1};

static void set_color(unsigned off, float r, float g, float b, float a) {
    float c[4] = {r, g, b, a};
    memcpy(memory + off, c, sizeof c);
}
static int pixels(unsigned off, unsigned r, unsigned g, unsigned b) {
    const uint8_t want[] = {(uint8_t)r, (uint8_t)g, (uint8_t)b, 255};
    for (int i = 0; i < W * H; i++)
        if (memcmp(memory + OUTPUT + off + i * 4, want, 4)) return 0;
    return 1;
}
static void submit_and_finish(NVNcommandHandle h) {
    NVNsync s; P(nvnSyncInitialize)(&s, &device);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
    require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "queue work completed");
    P(nvnSyncFinalize)(&s);
}
static NVNcommandHandle record_draw_ubo(unsigned ubo_off, uint64_t ubo_size, int compact_pair, unsigned out_off) {
    P(nvnCommandBufferBeginRecording)(&cmd);
    const NVNtexture *colors[] = {&target};
    const float vp[] = {0, 0, W, H}, black[] = {0, 0, 0, 1};
    P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferSetViewports)(&cmd, 0, 1, vp);
    P(nvnCommandBufferSetScissor)(&cmd, 0, 0, W, H);
    P(nvnCommandBufferClearColor)(&cmd, 0, black, 15);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_ubo, 3);
    if (compact_pair) {
        NVNbufferRange rg[2] = {
            {(NVNbufferAddress)(uintptr_t)(memory + ubo_off), ubo_size},
            {(NVNbufferAddress)(uintptr_t)(memory + UBO_B), 256},
        };
        P(nvnCommandBufferBindUniformBuffers)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, 2, rg);
    } else {
        P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, (NVNbufferAddress)(uintptr_t)(memory + ubo_off), ubo_size);
    }
    P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &target, NULL, &region, output_addr + out_off, 0);
    return P(nvnCommandBufferEndRecording)(&cmd);
}

int main(void) { @autoreleasepool {
    if (setvbuf(stdout, NULL, _IONBF, 0)) abort();
    mtl_init();
    int mode = mtl_ub_snap_mode();
    printf("mode: DM_NVN_UB_SNAP=%d\n", mode);

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct Args { constant float4 *cb0 [[id(0)]]; };\n"
         "vertex float4 v(uint i [[vertex_id]]) { const float2 p[] = {float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[i],0.5,1); }\n"
         "fragment float4 f_ubo(constant Args &a [[buffer(0)]]) { return a.cb0[0]; }\n"
        options:nil error:&err];
    if (!lib) fprintf(stderr, "%s\n", err.localizedDescription.UTF8String);
    require(lib != nil, "synthetic UBO shaders compile");

    NvShader *vs = [NvShader new]; vs->fn = [lib newFunctionWithName:@"v"];
    NvShader *fs = [NvShader new]; fs->stage = 1; fs->rf.color_mask = 1; fs->fn = [lib newFunctionWithName:@"f_ubo"];
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs;

    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    require(P(nvnDeviceInitialize)(&device, &db), "device initialized");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device);
    require(P(nvnQueueInitialize)(&queue, &qb), "queue initialized");
    require(!posix_memalign((void **)&memory, getpagesize(), POOL_BYTES), "pool storage allocated");
    memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x24);
    require(P(nvnMemoryPoolInitialize)(&pool, &pb), "pool initialized");

    NVNbufferBuilder bb = {0}; NVNbuffer out_buf;
    P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &device);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, OUTPUT, BYTES * 4);
    require(P(nvnBufferInitialize)(&out_buf, &bb), "readback buffer initialized");
    output_addr = P(nvnBufferGetAddress)(&out_buf);

    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb); P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT);
    require(P(nvnEventInitialize)(&event, &eb), "event initialized");

    require(P(nvnCommandBufferInitialize)(&cmd, &device), "command buffer initialized");
    P(nvnCommandBufferAddCommandMemory)(&cmd, &pool, CMD_OFF, CMD_LEN);

    NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&tb, W, H);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8); P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX_A);
    require(P(nvnTextureInitialize)(&target, &tb), "render target initialized");

    require(P(nvnProgramInitialize)(&prog_ubo, &device), "program initialized");
    prog_t *pt = (prog_t *)&prog_ubo; pt->serial = nvn_new_serial(); serial_put(pt->serial, pr);

    // 1. Post-submit CPU overwrite before replay begins (single OP_BIND_UBO_SMALL and compact OPC_UBO).
    for (int compact = 0; compact < 2; compact++) {
        uint64_t sub0 = g_ubs_sub, made0 = g_ubs_made;
        set_color(UBO_A, 1, 0, 0, 1);
        NVNcommandHandle h = record_draw_ubo(UBO_A, 256, compact, 0);
        nvn_queue_test_hold(1);
        P(nvnQueueSubmitCommands)(&queue, 1, &h);
        // Overwrite guest memory immediately after submit, before replay encodes it.
        set_color(UBO_A, 0, 1, 0, 1);
        NVNsync s; P(nvnSyncInitialize)(&s, &device);
        P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
        nvn_queue_test_hold(0);
        NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
        require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "submit overwrite run finished");
        P(nvnSyncFinalize)(&s);
        if (mode == 2) {
            CHECK(pixels(0, 255, 0, 0), compact ? "mode 2: compact OPC_UBO preserves submit-time red across post-submit overwrite" : "mode 2: OP_BIND_UBO_SMALL preserves submit-time red across post-submit overwrite");
            CHECK(g_ubs_sub > sub0 && g_ubs_made == made0, compact ? "mode 2: compact OPC_UBO uses single-copy GPU slab (0 arena fallback copies)" : "mode 2: OP_BIND_UBO_SMALL uses single-copy GPU slab (0 arena fallback copies)");
        } else {
            CHECK(pixels(0, 0, 255, 0), compact ? "mode <2: compact OPC_UBO reads overwritten green before encode" : "mode <2: OP_BIND_UBO_SMALL reads overwritten green before encode");
            if (mode == 1) CHECK(g_ubs_made > made0 && g_ubs_sub == sub0, "mode 1: uses encode-time arena snapshot");
        }
    }

    // 2. In-flight GPU write (CopyBufferToBuffer in Submit 1) must invalidate Submit 2's stale submit-time copy.
    {
        uint64_t sub_gpu0 = g_ubs_sub_gpu;
        set_color(UBO_A, 1, 0, 0, 1);
        set_color(UBO_SRC, 0, 0, 1, 1);
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferCopyBufferToBuffer)(&cmd, (NVNbufferAddress)(uintptr_t)(memory + UBO_SRC), (NVNbufferAddress)(uintptr_t)(memory + UBO_A), 256, 0);
        NVNcommandHandle h_copy = P(nvnCommandBufferEndRecording)(&cmd);
        NVNcommandHandle h_draw = record_draw_ubo(UBO_A, 256, 0, 0);
        nvn_queue_test_hold(1);
        P(nvnQueueSubmitCommands)(&queue, 1, &h_copy);
        P(nvnQueueSubmitCommands)(&queue, 1, &h_draw);
        NVNsync s; P(nvnSyncInitialize)(&s, &device);
        P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
        nvn_queue_test_hold(0);
        NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
        require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "in-flight GPU write test completed");
        P(nvnSyncFinalize)(&s);
        CHECK(pixels(0, 0, 0, 255), "in-flight GPU copy overrides stale submit-time snapshot (draws blue)");
        if (mode == 2) CHECK(g_ubs_sub_gpu > sub_gpu0, "mode 2: ubwp_since rejected submit-time copy after in-flight GPU write");
    }

    // 3. Same-submission UpdateUniformBuffer: Draw 1 sees red, UpdateUniformBuffer writes blue, Draw 2 sees blue (without rebinding UBO).
    {
        set_color(UBO_A, 1, 0, 0, 1);
        float blue_ubo[4] = {0, 0, 1, 1};
        const NVNtexture *colors[] = {&target};
        const float vp[] = {0, 0, W, H}, black[] = {0, 0, 0, 1};
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
        P(nvnCommandBufferSetViewports)(&cmd, 0, 1, vp);
        P(nvnCommandBufferSetScissor)(&cmd, 0, 0, W, H);
        P(nvnCommandBufferClearColor)(&cmd, 0, black, 15);
        P(nvnCommandBufferBindProgram)(&cmd, &prog_ubo, 3);
        P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, (NVNbufferAddress)(uintptr_t)(memory + UBO_A), 256);
        P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &target, NULL, &region, output_addr, 0);
        P(nvnCommandBufferUpdateUniformBuffer)(&cmd, (NVNbufferAddress)(uintptr_t)(memory + UBO_A), 256, 0, sizeof blue_ubo, blue_ubo);
        P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &target, NULL, &region, output_addr + BYTES, 0);
        NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&cmd);
        submit_and_finish(h);
        CHECK(pixels(0, 255, 0, 0), "same-submission draw 1 before UpdateUniformBuffer draws red");
        CHECK(pixels(BYTES, 0, 0, 255), "same-submission draw 2 after UpdateUniformBuffer draws blue");
    }

    // A write between draws must invalidate the snapshot without an intervening readback.
    uint32_t saved_extent = fs->cb_ext[0]; fs->cb_ext[0] = 16;
    for (int copy = 0; copy < 2; copy++) {
        set_color(UBO_A, 1, 0, 0, 1);
        set_color(UBO_SRC, 0, 0, 1, 1);
        const NVNtexture *colors[] = {&target};
        const float vp[] = {0, 0, W, H};
        float blue_ubo[4] = {0, 0, 1, 1};
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
        P(nvnCommandBufferSetViewports)(&cmd, 0, 1, vp);
        P(nvnCommandBufferSetScissor)(&cmd, 0, 0, W / 2, H);
        P(nvnCommandBufferBindProgram)(&cmd, &prog_ubo, 3);
        P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, (NVNbufferAddress)(uintptr_t)(memory + UBO_A), 8192);
        P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        if (copy) P(nvnCommandBufferCopyBufferToBuffer)(&cmd, (NVNbufferAddress)(uintptr_t)(memory + UBO_SRC), (NVNbufferAddress)(uintptr_t)(memory + UBO_A), sizeof blue_ubo, 0);
        else P(nvnCommandBufferUpdateUniformBuffer)(&cmd, (NVNbufferAddress)(uintptr_t)(memory + UBO_A), 8192, 0, sizeof blue_ubo, blue_ubo);
        P(nvnCommandBufferSetScissor)(&cmd, W / 2, 0, W / 2, H);
        P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &target, NULL, &region, output_addr, 0);
        submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));
        int ok = 1;
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
            const uint8_t want[] = {x < W / 2 ? 255 : 0, 0, x < W / 2 ? 0 : 255, 255};
            if (memcmp(memory + OUTPUT + (y * W + x) * 4, want, sizeof want)) ok = 0;
        }
        CHECK(ok, copy ? "a GPU copy between draws invalidates the cached uniform snapshot" : "an inline update between draws invalidates the cached uniform snapshot");
    }
    fs->cb_ext[0] = saved_extent;

    // 4. Cross-submission WaitEvent: Submit 1 waits on CPU event, Submit 2 is submitted BEFORE CPU writes UBO and signals event.
    {
        P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 0);
        set_color(UBO_A, 1, 0, 0, 1);
        P(nvnCommandBufferBeginRecording)(&cmd);
        P(nvnCommandBufferWaitEvent)(&cmd, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
        NVNcommandHandle h_wait = P(nvnCommandBufferEndRecording)(&cmd);
        NVNcommandHandle h_draw = record_draw_ubo(UBO_A, 256, 0, 0);
        P(nvnQueueSubmitCommands)(&queue, 1, &h_wait);
        P(nvnQueueSubmitCommands)(&queue, 1, &h_draw);
        // CPU legitimately writes UBO after Submit 2 was enqueued, then signals the event.
        set_color(UBO_A, 0, 1, 1, 1);
        P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
        NVNsync s; P(nvnSyncInitialize)(&s, &device);
        P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
        NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
        require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "cross-submit WaitEvent completed");
        P(nvnSyncFinalize)(&s);
        CHECK(pixels(0, 0, 255, 255), "cross-submit WaitEvent suppresses submit-time copy so post-submit CPU write is seen (cyan)");
        CHECK(atomic_load(&nq_pending_events) == 0, "nq_pending_events returns to 0 after WaitEvent finishes");
    }

    // 5. Internal unit checks (run once in default mode 2): table growth (>4,096 UBOs), big_pool span,
    // end-of-pool 256-byte zero-padding, ubwp/ubwp_wide watermark eviction, slab trim, ub_padded and ubo_read.
    if (mode == 2) {
        // 5a. Table growth past 4,096 unique UBOs (and slab reuse/trim)
        const uint64_t big_len = 64ull << 20;
        uint8_t *big_mem = mmap(NULL, big_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        require(big_mem != MAP_FAILED, "64 MiB big_pool storage allocated");
        mtl_pool_add(big_mem, big_len);
        uint64_t plo = 0, phi = 0;
        CHECK(mtl_pool_span((uint64_t)(uintptr_t)big_mem + 0x123400, &plo, &phi) && plo == (uint64_t)(uintptr_t)big_mem && phi == (uint64_t)(uintptr_t)big_mem + big_len,
              "mtl_pool_span resolves unchunked big_pool without creating chunks");
        mtl_ubq *t = mtl_ubq_begin();
        require(t != NULL, "mtl_ubq_begin succeeded");
        for (uint32_t i = 0; i < 5000; i++) {
            uint64_t a = (uint64_t)(uintptr_t)big_mem + (uint64_t)i * 256;
            *(uint32_t *)(uintptr_t)a = 0x5a000000u + i;
            mtl_ubq_take(t, a, 256);
        }
        // End-of-pool unaligned 48-byte binding (ub_bound=256 exceeds pool end by 208 bytes).
        uint64_t tail_addr = (uint64_t)(uintptr_t)big_mem + big_len - 48;
        memset((void *)(uintptr_t)tail_addr, 0xAB, 48);
        mtl_ubq_take(t, tail_addr, 48);
        mtl_ubq_seal(t);
        mtl_ubq_set(t);
        int all_ok = 1;
        for (uint32_t i = 0; i < 5000; i++) {
            uint64_t a = (uint64_t)(uintptr_t)big_mem + (uint64_t)i * 256;
            ubq_slot *qs = ubq_find_clean(a, 256);
            if (!qs || *(uint32_t *)qs->cpu != 0x5a000000u + i || !qs->gpu) { all_ok = 0; break; }
        }
        CHECK(all_ok && t->n == 5001, "ubq_grow handles 5,001 unique UBOs without dropping past 4,096");
        ubq_slot *tail_s = ubq_find_clean(tail_addr, 256);
        int tail_ok = tail_s && tail_s->copy_len == 48 && tail_s->len == 256;
        if (tail_ok) {
            for (int i = 0; i < 48; i++) if (tail_s->cpu[i] != 0xAB) tail_ok = 0;
            for (int i = 48; i < 256; i++) if (tail_s->cpu[i] != 0) tail_ok = 0;
        }
        CHECK(tail_ok, "end-of-pool 48-byte UBO copies 48 bytes and zero-pads to 256 without over-reading");

        // 5b. ub_padded and ubo_read read submit-time snapshot bytes after live overwrite.
        uint64_t a0 = (uint64_t)(uintptr_t)big_mem;
        *(uint32_t *)(uintptr_t)a0 = 0xDEADBEEFu;   // overwrite live memory after mtl_ubq_take captured 0x5a000000
        dm_host_mutex_lock(&g_sub_mu);
        mtl_sub_begin();
        S.ubo[1][0] = (p_bind_buf){1, 0, a0, 256};
        uint32_t read_w = 0;
        CHECK(ubo_read(1, 0, 0, 4, &read_w) && read_w == 0x5a000000u, "ubo_read returns submit-time snapshot after live overwrite");
        id<MTLBuffer> pbuf = nil;
        NvShader *dummy_sh = [NvShader new]; strcpy(dummy_sh->key, "ub_snap_pad");
        uint64_t pgpu = ub_padded(dummy_sh, 1, 0, &S.ubo[1][0], 256, 512, (const uint8_t *)(uintptr_t)a0, &pbuf);
        CHECK(pgpu && pbuf && *(const uint32_t *)((const uint8_t *)pbuf.contents + (pgpu - pbuf.gpuAddress)) == 0x5a000000u,
              "ub_padded copies submit-time snapshot after live overwrite");
        uint64_t sub_f = mtl_sub_commit();
        mtl_ubq_set(NULL);
        pthread_mutex_unlock(&g_sub_mu);
        mtl_wait(sub_f, 5000000000ull);
        mtl_ubq_release(t, sub_f);
        unsigned trimmed = 0;
        uint64_t freed_b = ubq_trim(0, &trimmed);
        CHECK(trimmed > 0 && freed_b > 0 && g_ubq_slabs_live == 0, "ubq_trim(0) reclaims all completed idle GPU slabs");
        dm_host_mutex_lock(&g_sub_mu);
        mtl_sub_begin();
        (void)blit();
        S.ubo[1][0] = (p_bind_buf){1, 0, a0, 8192}; args_dirty_ubo_reg(1, 0);
        *(uint32_t *)(big_mem + 16) = 0x735ac18du;
        NvShader *small = [NvShader new], *large = [NvShader new];
        small->cb_ext[0] = 16; large->cb_ext[0] = 32;
        nvn_rbind binding = {.kind = NVN_RB_CBUF, .reg = 0};
        __unsafe_unretained id<MTLBuffer> snap_buf = nil;
        uint64_t first = cbuf_slot_u(small, 1, &binding, pool_gen_cur(), &snap_buf);
        uint64_t lookups = g_ubs_reused;
        CHECK(cbuf_slot_u(small, 1, &binding, pool_gen_cur(), &snap_buf) == first && g_ubs_reused == lookups,
              "an unchanged uniform binding reuses its validated snapshot without another lookup");
        uint64_t second = cbuf_slot_u(large, 1, &binding, pool_gen_cur(), &snap_buf);
        CHECK(first && second && first != second && snap_buf && *(uint32_t *)((uint8_t *)snap_buf.contents + second - snap_buf.gpuAddress + 16) == 0x735ac18du,
              "a shader with a larger read extent gets all of its uniform bytes");
        CHECK(cbuf_slot_u(small, 1, &binding, pool_gen_cur(), &snap_buf) == first, "switching back to a smaller shader read extent preserves its snapshot");
        float updated[4] = {0, 0, 1, 1};
        mtl_sub_update(updated, a0, sizeof updated);
        CHECK(!g_nubd && cbuf_slot_u(small, 1, &binding, pool_gen_cur(), &snap_buf) != first, "a non-deferred upload invalidates the cached uniform snapshot");
        sub_f = mtl_sub_commit();
        pthread_mutex_unlock(&g_sub_mu);
        mtl_wait(sub_f, 5000000000ull);
        mtl_pool_del(big_mem);
        munmap(big_mem, big_len);

        // 5c. ubwp and ubwp_wide watermark eviction prevents unbounded growth and g_ubwp_all poisoning.
        dm_host_mutex_lock(&g_sub_mu);
        uint64_t f_old = mtl_completed_fence();
        uint64_t f_live = f_old + 50;
        uint64_t old_all = g_ubwp_all;
        for (int i = 0; i < UBWP_WIDE + 64; i++) {
            uint64_t lo = 0x100000000ull + (uint64_t)i * 0x2000000ull;
            ubwp_mark(lo, lo + ((uint64_t)GW_PAGES << 12), f_old);
        }
        CHECK(g_ubwp_all == old_all && g_ubwp_nwide <= UBWP_WIDE, "ubwp_wide evicts completed entries instead of poisoning g_ubwp_all");
        ubwp_mark(0x900000000ull, 0x900000000ull + ((uint64_t)GW_PAGES << 12), f_live);
        CHECK(ubwp_since(0x900000000ull, 0x900001000ull, f_old) == 1, "ubwp_since still catches live wide GPU write after eviction");
        uint64_t cap0 = g_ubwp_cap ? g_ubwp_cap : (1ull << 14);
        for (uint64_t i = 0; i < cap0; i++) ubwp_page(0x800000ull + i, f_old);
        CHECK(g_ubwp_cap == cap0, "g_ubwp compacts completed pages without growing capacity");
        pthread_mutex_unlock(&g_sub_mu);
    }

    printf("t_ub_snap: %d checks, %d failed\n", checks, failures);
    return failures != 0;
} }
