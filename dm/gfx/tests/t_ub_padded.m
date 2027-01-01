// Short-bound uniform buffer padding (ub_padded) coherence with GPU writers (issue #4510):
// - compute dispatch reading a short-bound UBO (ub_bound(size) < 4 * fixw) after non-deferred OP_UPDATE_UB;
// - in-place OP_UPDATE_UB and CopyBufferToBuffer into an already-bound short UBO without rebinding (pend_add -> ubd_dirty);
// - compute dispatch reading a short-bound UBO after CopyBufferToBuffer (opaque GPU write -> GPU blit copy + blit->dispatch barrier);
// - render draw reading a GPU-written short-bound UBO inside an already-open pass (pre-encoder GPU blit cleanly splits pass) and reading 0 past ub_bound(size);
// - partial deferred OP_UPDATE_UB covering a sub-256-byte binding whose rounded live span is 256 bytes.
#include <game_profile.h>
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
    W = 4, H = 4, BYTES = W * H * 4, POOL_BYTES = 2 << 20,
    CMD_OFF = 0, CMD_LEN = 0x80000,
    TEX_A = 0x80000, OUT_TEX = 0xa0000, OUT_CS = 0xa2000,
    UBO_CS = 0xc0000, UBO_SRC = 0xc1000, UBO_G0 = 0xc2000, UBO_G1 = 0xc3000, UBO_G2 = 0xc4000,
};

static NVNdevice device;
static NVNqueue queue;
static NVNmemoryPool pool;
static NVNcommandBuffer cmd;
static NVNtexture target;
static uint8_t *memory;
static NVNbufferAddress pool_addr;
static const NVNcopyRegion region = {0, 0, 0, W, H, 1};

static void submit_and_finish(NVNcommandHandle h) {
    NVNsync s; P(nvnSyncInitialize)(&s, &device);
    P(nvnQueueSubmitCommands)(&queue, 1, &h);
    P(nvnQueueFenceSync)(&queue, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
    require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "queue work completed");
    P(nvnSyncFinalize)(&s);
}
static int tex_is(unsigned off, uint8_t r, uint8_t g, uint8_t b, uint8_t a) {
    const uint8_t want[] = {r, g, b, a};
    for (int i = 0; i < W * H; i++)
        if (memcmp(memory + OUT_TEX + off + i * 4, want, 4)) return 0;
    return 1;
}

int main(void) { @autoreleasepool {
    if (setvbuf(stdout, NULL, _IONBF, 0)) abort();
    mtl_init();

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct CsArgs { constant uint4 *cb0 [[id(0)]]; device uint4 *out [[id(1)]]; };\n"
         "kernel void cs_pad(constant CsArgs &a [[buffer(0)]], uint tid [[thread_position_in_grid]]) {\n"
         "    if (tid == 0) {\n"
         "        a.out[0] = a.cb0[0];\n"   // inside live [0, 256)
         "        a.out[1] = a.cb0[32];\n"  // byte 512: past ub_bound(256), must read 0
         "    }\n"
         "}\n"
         "struct FsArgs { constant float4 *cb0 [[id(0)]]; };\n"
         "vertex float4 v_full(uint i [[vertex_id]]) {\n"
         "    const float2 p[] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
         "    return float4(p[i], 0.5, 1.0);\n"
         "}\n"
         "fragment float4 f_pad(constant FsArgs &a [[buffer(0)]]) {\n"
         "    float4 v = a.cb0[0];\n"
         "    float4 tail = a.cb0[32];\n"   // byte 512: must read 0
         "    return float4(v.x, v.y, v.z + tail.x + tail.y + tail.z + tail.w, 1.0);\n"
         "}\n"
        options:nil error:&err];
    if (!lib) fprintf(stderr, "%s\n", err.localizedDescription.UTF8String);
    require(lib != nil, "synthetic ub_padded shaders compile");

    // Compute program reading cb0 with fixw = 256 (1024 bytes) and sbuf0 rw.
    NvShader *cs = [NvShader new];
    strcpy(cs->key, "t_ub_padded_cs");
    cs->stage = 5; cs->fn = [lib newFunctionWithName:@"cs_pad"];
    cs->rf.tg[0] = 1; cs->rf.tg[1] = 1; cs->rf.tg[2] = 1;
    cs->rf.nb = 2;
    cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0, .fixw = 256};
    cs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1, .rw = 1};
    cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0]; cs->arg_len = cs->ae.encodedLength;
    NvProg *pr_cs = [NvProg new]; pr_cs->sh[5] = cs;

    // Graphics program reading fragment cb0 with fixw = 256 (1024 bytes).
    NvShader *vs = [NvShader new]; strcpy(vs->key, "t_ub_padded_vs"); vs->fn = [lib newFunctionWithName:@"v_full"];
    NvShader *fs = [NvShader new]; strcpy(fs->key, "t_ub_padded_fs"); fs->stage = 1; fs->rf.color_mask = 1;
    fs->fn = [lib newFunctionWithName:@"f_pad"];
    fs->rf.nb = 1;
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0, .fixw = 256};
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    NvProg *pr_gfx = [NvProg new]; pr_gfx->sh[0] = vs; pr_gfx->sh[1] = fs;

    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    require(P(nvnDeviceInitialize)(&device, &db), "device initialized");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device);
    require(P(nvnQueueInitialize)(&queue, &qb), "queue initialized");
    require(!posix_memalign((void **)&memory, getpagesize(), POOL_BYTES), "pool storage allocated");
    memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x24);
    require(P(nvnMemoryPoolInitialize)(&pool, &pb), "pool initialized");

    NVNbufferBuilder bb = {0}; NVNbuffer full_buf;
    P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &device);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, 0, POOL_BYTES);
    require(P(nvnBufferInitialize)(&full_buf, &bb), "full pool buffer initialized");
    pool_addr = P(nvnBufferGetAddress)(&full_buf);

    require(P(nvnCommandBufferInitialize)(&cmd, &device), "command buffer initialized");
    P(nvnCommandBufferAddCommandMemory)(&cmd, &pool, CMD_OFF, CMD_LEN);

    NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&tb, W, H);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8); P(nvnTextureBuilderSetStorage)(&tb, &pool, TEX_A);
    require(P(nvnTextureInitialize)(&target, &tb), "render target initialized");

    NVNprogram prog_cs, prog_gfx;
    require(P(nvnProgramInitialize)(&prog_cs, &device), "compute program initialized");
    { prog_t *pt = (prog_t *)&prog_cs; pt->serial = nvn_new_serial(); serial_put(pt->serial, pr_cs); }
    require(P(nvnProgramInitialize)(&prog_gfx, &device), "graphics program initialized");
    { prog_t *pt = (prog_t *)&prog_gfx; pt->serial = nvn_new_serial(); serial_put(pt->serial, pr_gfx); }

    // Fill UBO_CS and its tail (bytes 256..1024) with non-zero garbage so stale reads or missing zero-padding fail loudly.
    memset(memory + UBO_CS, 0xEE, 1024);
    uint32_t upd1[4] = {0x11111111u, 0x22222222u, 0x33333333u, 0x44444444u};
    uint32_t upd2[4] = {0x55555555u, 0x66666666u, 0x77777777u, 0x88888888u};
    uint32_t cpy3[4] = {0xaaaaaaaau, 0xbbbbbbbbu, 0xccccccccu, 0xddddddddu};
    memcpy(memory + UBO_SRC, cpy3, sizeof cpy3);

    // 1-3. Compute stage: non-deferred UpdateUniformBuffer, in-place UpdateUniformBuffer without rebind, and CopyBufferToBuffer without rebind.
    P(nvnCommandBufferBeginRecording)(&cmd);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_cs, NVN_SHADER_STAGE_COMPUTE_BIT);
    P(nvnCommandBufferUpdateUniformBuffer)(&cmd, pool_addr + UBO_CS, 256, 0, sizeof upd1, upd1);
    P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, pool_addr + UBO_CS, 256);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, pool_addr + OUT_CS, 32);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);

    // In-place UpdateUniformBuffer on the same already-bound short UBO (no BindUniformBuffer call).
    P(nvnCommandBufferUpdateUniformBuffer)(&cmd, pool_addr + UBO_CS, 256, 0, sizeof upd2, upd2);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, pool_addr + OUT_CS + 32, 32);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);

    // Opaque GPU CopyBufferToBuffer into the same already-bound short UBO (no BindUniformBuffer call).
    P(nvnCommandBufferCopyBufferToBuffer)(&cmd, pool_addr + UBO_SRC, pool_addr + UBO_CS, sizeof cpy3, 0);
    P(nvnCommandBufferBindStorageBuffer)(&cmd, NVN_SHADER_STAGE_COMPUTE, 0, pool_addr + OUT_CS + 64, 32);
    P(nvnCommandBufferDispatchCompute)(&cmd, 1, 1, 1);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));

    const uint32_t *o1 = (const uint32_t *)(memory + OUT_CS);
    const uint32_t *o2 = (const uint32_t *)(memory + OUT_CS + 32);
    const uint32_t *o3 = (const uint32_t *)(memory + OUT_CS + 64);
    const uint32_t zeros[4] = {0, 0, 0, 0};
    CHECK(!memcmp(o1, upd1, 16) && !memcmp(o1 + 4, zeros, 16), "compute short UBO reads non-deferred OP_UPDATE_UB and zeros past ub_bound");
    CHECK(!memcmp(o2, upd2, 16) && !memcmp(o2 + 4, zeros, 16), "compute short UBO sees in-place OP_UPDATE_UB without rebind (ubd_dirty)");
    CHECK(!memcmp(o3, cpy3, 16) && !memcmp(o3 + 4, zeros, 16), "compute short UBO reads CopyBufferToBuffer via GPU blit and zeros past ub_bound");

    // 4. Graphics stage: GPU-written short UBO bound inside an already-open render pass, plus partial deferred UpdateUniformBuffer.
    memset(memory + UBO_G0, 0, 1024);
    memset(memory + UBO_G1, 0, 1024);
    memset(memory + UBO_G2, 0, 1024);
    float red[4]   = {1, 0, 0, 1};
    float green[4] = {0, 1, 0, 1};
    float blue[4]  = {0, 0, 1, 1};
    float bad[4]   = {1, 1, 1, 1};
    memcpy(memory + UBO_G0, red, sizeof red);
    memcpy(memory + UBO_G0 + 512, bad, sizeof bad);   // past ub_bound(256): must read 0
    memcpy(memory + UBO_G1, red, sizeof red);         // stale before CopyBufferToBuffer writes green
    memcpy(memory + UBO_G1 + 512, bad, sizeof bad);   // past ub_bound(256): must read 0
    memcpy(memory + UBO_SRC, green, sizeof green);
    memcpy(memory + UBO_G2, red, sizeof red);         // stale before in-pass UpdateUniformBuffer writes blue
    memcpy(memory + UBO_G2 + 512, bad, sizeof bad);   // past ub_bound(64)->256: must read 0

    P(nvnCommandBufferBeginRecording)(&cmd);
    // Copy green into UBO_G1 before the render pass begins (opaque GPU write).
    P(nvnCommandBufferCopyBufferToBuffer)(&cmd, pool_addr + UBO_SRC, pool_addr + UBO_G1, sizeof green, 0);
    const NVNtexture *colors[] = {&target};
    const float vp[] = {0, 0, W, H}, black[] = {0, 0, 0, 1};
    P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferSetViewports)(&cmd, 0, 1, vp);
    P(nvnCommandBufferSetScissor)(&cmd, 0, 0, W, H);
    P(nvnCommandBufferClearColor)(&cmd, 0, black, 15);
    P(nvnCommandBufferBindProgram)(&cmd, &prog_gfx, 3);
    // Draw 1 opens the pass using clean UBO_G0 (red).
    P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, pool_addr + UBO_G0, 256);
    P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    // Draw 2 binds GPU-written short UBO_G1 (green) while the pass is already open.
    P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, pool_addr + UBO_G1, 256);
    P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &target, NULL, &region, pool_addr + OUT_TEX, 0);

    // Draw 3: in-pass deferred UpdateUniformBuffer of 16 bytes into a 64-byte binding (live = 256, need = 1024).
    P(nvnCommandBufferSetRenderTargets)(&cmd, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferClearColor)(&cmd, 0, black, 15);
    P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, pool_addr + UBO_G0, 256);
    P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    P(nvnCommandBufferUpdateUniformBuffer)(&cmd, pool_addr + UBO_G2, 64, 0, sizeof blue, blue);
    P(nvnCommandBufferBindUniformBuffer)(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, pool_addr + UBO_G2, 64);
    P(nvnCommandBufferDrawArrays)(&cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    P(nvnCommandBufferCopyTextureToBuffer)(&cmd, &target, NULL, &region, pool_addr + OUT_TEX + BYTES, 0);
    submit_and_finish(P(nvnCommandBufferEndRecording)(&cmd));

    CHECK(tex_is(0, 0, 255, 0, 255), "render draw in open pass reads CopyBufferToBuffer short UBO (green) and zeros past ub_bound");
    CHECK(tex_is(BYTES, 0, 0, 255, 255), "render draw reads partial deferred OP_UPDATE_UB short UBO (blue) and zeros past ub_bound");

    CHECK(atomic_load(&g_red_once[209]) == 0, "no unprepared GPU-writer fallback RED_ONCE fired");
    printf("t_ub_padded: %d checks, %d failed\n", checks, failures);
    return failures != 0;
} }
