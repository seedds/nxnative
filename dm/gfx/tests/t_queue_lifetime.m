// Submitted commands own their CPU descriptors. Pool storage and shader code stay
// alive while a wait parks the queue; only program/texture objects are reused.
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
void crash_install(void);
uint64_t now_ns(void) { return bp_now(); }
static int checks, failures;
#define CHECK(c, name) do { int check_ok = !!(c); checks++; failures += !check_ok; printf("%s: %s\n", check_ok ? "PASS" : "FAIL", name); } while (0)
static void require(int ok, const char *name) { CHECK(ok, name); if (!ok) exit(2); }
enum { W = 8, H = 8, BYTES = W * H * 4, POOL_BYTES = 1 << 20, TEX_A = 0x80000, TEX_B = 0x90000, OUTPUT = 0xa0000, EVENT = 0xa1000 };
static NVNdevice device; static NVNqueue queues[2]; static NVNmemoryPool pool; static NVNcommandBuffer command;
static NVNevent event; static NVNtexture target, replacement; static uint8_t *memory; static NVNbufferAddress output;
static dispatch_semaphore_t cancel_rescue, rescue_done;
static const NVNcopyRegion region = {0, 0, 0, W, H, 1};

static int landed(NVNsync *sync, uint64_t timeout) {
    NVNsyncWaitResult r = P(nvnSyncWait)(sync, timeout);
    return r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED;
}
static void submit(int queue, NVNcommandHandle handle, NVNsync *sync) {
    P(nvnSyncInitialize)(sync, &device); P(nvnQueueSubmitCommands)(&queues[queue], 1, &handle);
    // The queue-tail receipt includes retiring this job's CPU descriptors.
    P(nvnQueueFenceSync)(&queues[queue], sync, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
}
static void finish(NVNsync *sync) {
    require(landed(sync, 5000000000ull), "queue tail and GPU work complete");
    P(nvnSyncFinalize)(sync);
}
static void park(void) {
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 0);
    cancel_rescue = dispatch_semaphore_create(0); rescue_done = dispatch_semaphore_create(0);
    dispatch_semaphore_t cancel = cancel_rescue, done = rescue_done;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        if (dispatch_semaphore_wait(cancel, dispatch_time(DISPATCH_TIME_NOW, 2000000000ll))) P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1);
        dispatch_semaphore_signal(done);
    });
}
static void release(void) {
    // Every assertion path releases the event. The watchdog also releases a
    // broken implementation that blocks QueueSubmitCommands on the CPU.
    P(nvnEventSignal)(&event, NVN_EVENT_SIGNAL_MODE_WRITE, 1); dispatch_semaphore_signal(cancel_rescue);
    require(!dispatch_semaphore_wait(rescue_done, dispatch_time(DISPATCH_TIME_NOW, 3000000000ll)), "event rescue worker retired");
}
static int pixels(unsigned offset, unsigned r, unsigned g, unsigned b) {
    const uint8_t want[] = {r, g, b, 255};
    for (int i = 0; i < W * H; i++) if (memcmp(memory + OUTPUT + offset + i * 4, want, 4)) return 0;
    return 1;
}
static int pixels_rgba(unsigned offset, unsigned r, unsigned g, unsigned b, unsigned a) {
    const uint8_t want[] = {r, g, b, a};
    for (int i = 0; i < W * H; i++) if (memcmp(memory + OUTPUT + offset + i * 4, want, 4)) return 0;
    return 1;
}
static void fill_rgba(uint8_t *dst, size_t bytes, uint8_t r, uint8_t g, uint8_t b, uint8_t a) {
    const uint8_t px[4] = {r, g, b, a};
    for (size_t i = 0; i + 4 <= bytes; i += 4) memcpy(dst + i, px, 4);
}
static void init_texture(NVNtexture *texture, unsigned offset) {
    NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&tb, W, H);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8); P(nvnTextureBuilderSetStorage)(&tb, &pool, offset);
    require(P(nvnTextureInitialize)(texture, &tb), "texture initialized on retained backing storage");
}
static void init_program(NVNprogram *program, NvProg *compiled) {
    require(P(nvnProgramInitialize)(program, &device), "program object initialized");
    // Synthetic MSL replaces only game shader loading; recording and submission
    // use the public NVN entry points and the real serial ownership table.
    prog_t *p = (prog_t *)program; p->serial = nvn_new_serial(); serial_put(p->serial, compiled);
}
static NVNcommandHandle record(NVNtexture *texture, NVNprogram *program, int wait, int draw, unsigned offset) {
    P(nvnCommandBufferBeginRecording)(&command);
    if (wait) P(nvnCommandBufferWaitEvent)(&command, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
    const NVNtexture *colors[] = {texture}; const float viewport[] = {0, 0, W, H}, blue[] = {0, 0, 1, 1};
    P(nvnCommandBufferSetRenderTargets)(&command, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferSetViewports)(&command, 0, 1, viewport); P(nvnCommandBufferSetScissor)(&command, 0, 0, W, H);
    P(nvnCommandBufferClearColor)(&command, 0, blue, 15);
    if (program) P(nvnCommandBufferBindProgram)(&command, program, 3);
    if (draw) P(nvnCommandBufferDrawArrays)(&command, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, texture, NULL, &region, output + offset, 0);
    return P(nvnCommandBufferEndRecording)(&command);
}
int main(void) { @autoreleasepool {
    if (setvbuf(stdout, NULL, _IONBF, 0)) abort(); crash_install(); mtl_init(); NSError *error = nil;
    id<MTLLibrary> library = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct SampleArgs { texture2d<float> t [[id(0)]]; };\n"
        "vertex float4 v(uint i [[vertex_id]]) { const float2 p[] = {float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[i],0.5,1); }\n"
        "fragment float4 red() { return float4(1,0,0,1); } fragment float4 green() { return float4(0,1,0,1); }\n"
        "fragment float4 sample_tex(constant SampleArgs &a [[buffer(0)]]) { return a.t.read(uint2(0,0), 0); }\n"
        options:nil error:&error];
    if (!library) fprintf(stderr, "%s\n", error.localizedDescription.UTF8String);
    require(library != nil, "synthetic shaders compile");
    NvShader *vs = [NvShader new]; vs->fn = [library newFunctionWithName:@"v"];
    NvProg *red = [NvProg new], *green = [NvProg new]; red->sh[0] = green->sh[0] = vs;
    for (int i = 0; i < 2; i++) {
        NvShader *fs = [NvShader new]; fs->stage = 1; fs->rf.color_mask = 1; fs->fn = [library newFunctionWithName:i ? @"green" : @"red"];
        (i ? green : red)->sh[1] = fs;
    }
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db); require(P(nvnDeviceInitialize)(&device, &db), "device initialized");
    for (int i = 0; i < 2; i++) { NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &device); require(P(nvnQueueInitialize)(&queues[i], &qb), "queue initialized"); }
    require(!posix_memalign((void **)&memory, getpagesize(), POOL_BYTES), "pool storage allocated"); memset(memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x24); require(P(nvnMemoryPoolInitialize)(&pool, &pb), "pool initialized");
    NVNbufferBuilder bb = {0}; NVNbuffer buffer; P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &device);
    P(nvnBufferBuilderSetStorage)(&bb, &pool, OUTPUT, BYTES * 2); require(P(nvnBufferInitialize)(&buffer, &bb), "readback buffer initialized"); output = P(nvnBufferGetAddress)(&buffer);
    NVNeventBuilder eb = {0}; P(nvnEventBuilderSetDefaults)(&eb); P(nvnEventBuilderSetStorage)(&eb, &pool, EVENT); require(P(nvnEventInitialize)(&event, &eb), "event initialized");
    require(P(nvnCommandBufferInitialize)(&command, &device), "command buffer initialized"); P(nvnCommandBufferAddCommandMemory)(&command, &pool, 0, TEX_A);
    init_texture(&target, TEX_A); init_texture(&replacement, TEX_B);
    NVNprogram reused, stable_red, stable_green; init_program(&reused, red); init_program(&stable_red, red); init_program(&stable_green, green);
    NVNsync sync;
    submit(0, record(&target, &reused, 0, 1, 0), &sync); finish(&sync); CHECK(pixels(0, 255, 0, 0), "original program draws red before reuse");

    puts("CASE submitted program object reused behind an event");
    park(); memset(memory + OUTPUT, 0x5a, BYTES);
    submit(0, record(&target, &reused, 1, 1, 0), &sync);
    CHECK(!landed(&sync, 100000000ull), "submitted draw is still parked before object reuse");
    P(nvnProgramFinalize)(&reused); init_program(&reused, green);
    release(); finish(&sync); CHECK(pixels(0, 255, 0, 0), "parked draw retains its original red program");
    submit(0, record(&target, &reused, 0, 1, 0), &sync); finish(&sync); CHECK(pixels(0, 0, 255, 0), "later bind sees the reused green program object");

    puts("CASE program object reused at the same address before submit");
    P(nvnProgramFinalize)(&reused); init_program(&reused, red);
    NVNcommandHandle h_red = record(&target, &reused, 0, 1, 0);
    // Keep the first serial live (as a game that moves/reuses NVNprogram storage does) and overwrite the same address with green before either handle is submitted.
    init_program(&reused, green);
    NVNcommandHandle h_green = record(&target, &reused, 0, 1, BYTES);
    NVNcommandHandle both[2] = {h_red, h_green};
    P(nvnSyncInitialize)(&sync, &device);
    P(nvnQueueSubmitCommands)(&queues[0], 2, both);
    P(nvnQueueFenceSync)(&queues[0], &sync, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    finish(&sync);
    CHECK(pixels(0, 255, 0, 0) && pixels(BYTES, 0, 255, 0), "same-address program reuse before submit keeps both recordings' original programs");

    puts("CASE program page unmapped between recording and submit");
    size_t pg_sz = (size_t)getpagesize();
    NVNprogram *mapped_prog = mmap(NULL, pg_sz, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    require(mapped_prog != MAP_FAILED, "mapped page allocated for NVNprogram");
    init_program(mapped_prog, red);
    uint64_t mapped_ser = ((prog_t *)mapped_prog)->serial;
    NVNcommandHandle h_unmapped = record(&target, mapped_prog, 0, 1, 0);
    require(munmap(mapped_prog, pg_sz) == 0, "NVNprogram page unmapped before submit");
    submit(0, h_unmapped, &sync); finish(&sync);
    CHECK(pixels(0, 255, 0, 0), "submitting a recording after unmapping NVNprogram draws without faulting");
    { prog_t rel = {.serial = mapped_ser}; pthread_mutex_lock(&g_sub_mu); mtl_prog_release(&rel); pthread_mutex_unlock(&g_sub_mu); }

    puts("CASE bound program survives retiring its owning job");
    submit(0, record(&target, &stable_red, 0, 1, 0), &sync); finish(&sync); CHECK(pixels(0, 255, 0, 0), "job A binds and draws red");
    submit(1, record(&target, &stable_green, 0, 1, 0), &sync); finish(&sync); CHECK(pixels(0, 0, 255, 0), "another queue binds and draws green after job A retires");
    submit(0, record(&target, NULL, 0, 1, 0), &sync); finish(&sync); CHECK(pixels(0, 255, 0, 0), "job B draws with its queue's red program without another bind");

    puts("CASE cross-queue coalescing preserves bound program and target across retired jobs");
    {
        NVNsync sync_ab, sync_bc, sync_done;
        P(nvnSyncInitialize)(&sync_ab, &device); P(nvnSyncInitialize)(&sync_bc, &device); P(nvnSyncInitialize)(&sync_done, &device);
        memset(memory + OUTPUT, 0x5a, BYTES * 2);
        park();
        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferWaitEvent)(&command, &event, NVN_EVENT_WAIT_MODE_EQUAL, 1);
        const NVNtexture *ca[] = {&target}; const float vp[] = {0, 0, W, H}, blue[] = {0, 0, 1, 1};
        P(nvnCommandBufferSetRenderTargets)(&command, 1, ca, NULL, NULL, NULL);
        P(nvnCommandBufferSetViewports)(&command, 0, 1, vp); P(nvnCommandBufferSetScissor)(&command, 0, 0, W, H);
        P(nvnCommandBufferClearColor)(&command, 0, blue, 15);
        P(nvnCommandBufferBindProgram)(&command, &stable_red, 3);
        P(nvnCommandBufferDrawArrays)(&command, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferFenceSync)(&command, &sync_ab, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
        NVNcommandHandle h_a = P(nvnCommandBufferEndRecording)(&command);

        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferWaitSync)(&command, &sync_ab);
        const NVNtexture *cb[] = {&replacement};
        P(nvnCommandBufferSetRenderTargets)(&command, 1, cb, NULL, NULL, NULL);
        P(nvnCommandBufferSetViewports)(&command, 0, 1, vp); P(nvnCommandBufferSetScissor)(&command, 0, 0, W, H);
        P(nvnCommandBufferClearColor)(&command, 0, blue, 15);
        P(nvnCommandBufferBindProgram)(&command, &stable_green, 3);
        P(nvnCommandBufferDrawArrays)(&command, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferCopyTextureToBuffer)(&command, &replacement, NULL, &region, output + BYTES, 0);
        P(nvnCommandBufferFenceSync)(&command, &sync_bc, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
        NVNcommandHandle h_b = P(nvnCommandBufferEndRecording)(&command);

        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferWaitSync)(&command, &sync_bc);
        P(nvnCommandBufferDrawArrays)(&command, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferCopyTextureToBuffer)(&command, &target, NULL, &region, output, 0);
        NVNcommandHandle h_c = P(nvnCommandBufferEndRecording)(&command);

        P(nvnQueueSubmitCommands)(&queues[0], 1, &h_a);
        P(nvnQueueSubmitCommands)(&queues[1], 1, &h_b);
        P(nvnQueueSubmitCommands)(&queues[0], 1, &h_c);
        P(nvnQueueFenceSync)(&queues[0], &sync_done, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
        release();
        finish(&sync_done);
        CHECK(pixels(0, 255, 0, 0) && pixels(BYTES, 0, 255, 0), "cross-queue coalesced fence/sync handoffs preserve both queues' bindings");
        // Verify queues[0]'s preserved program and target also survive after all coalesced jobs are freed.
        memset(memory + OUTPUT, 0x5a, BYTES);
        P(nvnCommandBufferBeginRecording)(&command);
        P(nvnCommandBufferDrawArrays)(&command, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        P(nvnCommandBufferCopyTextureToBuffer)(&command, &target, NULL, &region, output, 0);
        submit(0, P(nvnCommandBufferEndRecording)(&command), &sync); finish(&sync);
        CHECK(pixels(0, 255, 0, 0), "queue 0 still draws with its preserved red program after coalesced jobs retire");
        P(nvnSyncFinalize)(&sync_ab); P(nvnSyncFinalize)(&sync_bc);
    }

    puts("CASE submitted texture object reused behind an event");
    submit(0, record(&replacement, NULL, 0, 0, BYTES), &sync); finish(&sync); CHECK(pixels(BYTES, 0, 0, 255), "replacement texture backing starts blue");
    park(); submit(0, record(&target, &stable_red, 1, 1, 0), &sync);
    CHECK(!landed(&sync, 100000000ull), "submitted draw is still parked before texture object reuse");
    P(nvnTextureFinalize)(&target); init_texture(&target, TEX_B);
    release(); finish(&sync); CHECK(pixels(0, 255, 0, 0), "parked draw and copy retain the original texture descriptor");
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &replacement, NULL, &region, output + BYTES, 0);
    submit(0, P(nvnCommandBufferEndRecording)(&command), &sync); finish(&sync);
    CHECK(pixels(BYTES, 0, 0, 255), "queued draw did not write the replacement texture's backing");

    puts("CASE buffer-to-texture upload overwritten before submit reads live bytes");
    const size_t source = EVENT + 0x1000;
    for (size_t i = 0; i < BYTES; i += 4) memcpy(memory + source + i, (uint8_t[]){255, 0, 0, 255}, 4);
    P(nvnCommandBufferBeginRecording)(&command);
    P(nvnCommandBufferCopyBufferToTexture)(&command, (uintptr_t)(memory + source), &target, NULL, &region, 0);
    P(nvnCommandBufferCopyTextureToBuffer)(&command, &target, NULL, &region, output, 0);
    NVNcommandHandle ordinary = P(nvnCommandBufferEndRecording)(&command);
    for (size_t i = 0; i < BYTES; i += 4) memcpy(memory + source + i, (uint8_t[]){0, 0, 255, 255}, 4);
    submit(0, ordinary, &sync); finish(&sync);
    CHECK(pixels(0, 0, 0, 255), "an ordinary upload still reads the live buffer in command order");

    puts("CASE coalesced submissions see CPU texture writes (hot edge, protected page, dirty upload)");
    {
        P(nvnQueueFinish)(&queues[0]); P(nvnQueueFinish)(&queues[1]);
        size_t pg = (size_t)getpagesize();
        size_t tpool_len = pg * 8;
        uint8_t *tmem = mmap(NULL, tpool_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        require(tmem != MAP_FAILED, "coalesce texture pool storage mapped");
        memset(tmem, 0, tpool_len);
        NVNmemoryPool tpool;
        NVNmemoryPoolBuilder tpb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&tpb); P(nvnMemoryPoolBuilderSetDevice)(&tpb, &device);
        P(nvnMemoryPoolBuilderSetStorage)(&tpb, tmem, tpool_len);
        P(nvnMemoryPoolBuilderSetFlags)(&tpb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        require(P(nvnMemoryPoolInitialize)(&tpool, &tpb), "coalesce texture pool initialized");

        NVNtexturePool tex_pool;
        require(P(nvnTexturePoolInitialize)(&tex_pool, &pool, 0xd0000, 64), "texture descriptor pool initialized");

        NvShader *fs_sample = [NvShader new];
        fs_sample->stage = 1; fs_sample->rf.color_mask = 1;
        fs_sample->fn = [library newFunctionWithName:@"sample_tex"];
        snprintf(fs_sample->key, sizeof fs_sample->key, "0000000000000099_b");
        fs_sample->ae = [fs_sample->fn newArgumentEncoderWithBufferIndex:0];
        fs_sample->arg_len = fs_sample->ae.encodedLength;
        fs_sample->rf.nb = 1;
        fs_sample->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 0, .aid = 0};
        NvProg *sample_p = [NvProg new]; sample_p->sh[0] = vs; sample_p->sh[1] = fs_sample;
        NVNprogram sample_prog; init_program(&sample_prog, sample_p);

        NVNtexture rt0, rt1, hot_tex, prot_tex, ft_tex;
        init_texture(&rt0, 0xb0000);
        init_texture(&rt1, 0xc0000);

        NVNpackagedTextureLayout pkg_layout = {0};
        size_t hot_off = pg - 4096;
        NVNtextureBuilder tb = {0}; P(nvnTextureBuilderSetDefaults)(&tb); P(nvnTextureBuilderSetDevice)(&tb, &device);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&tb, W, H);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
        P(nvnTextureBuilderSetPackagedTextureLayout)(&tb, &pkg_layout);
        P(nvnTextureBuilderSetStorage)(&tb, &tpool, hot_off);
        require(P(nvnTextureInitialize)(&hot_tex, &tb), "hot-edge packaged texture initialized");
        require(((const tex_t *)&hot_tex)->L.size <= 4096, "hot-edge texture lies wholly within shared page 0");

        P(nvnTextureBuilderSetStorage)(&tb, &tpool, pg * 2);
        require(P(nvnTextureInitialize)(&prot_tex, &tb), "protected packaged texture initialized");

        NVNtextureBuilder ftb = {0}; P(nvnTextureBuilderSetDefaults)(&ftb); P(nvnTextureBuilderSetDevice)(&ftb, &device);
        P(nvnTextureBuilderSetTarget)(&ftb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&ftb, W, H);
        P(nvnTextureBuilderSetFormat)(&ftb, NVN_FORMAT_RGBA8);
        P(nvnTextureBuilderSetStorage)(&ftb, &tpool, pg * 4);
        require(P(nvnTextureInitialize)(&ft_tex, &ftb), "dirty-upload texture initialized");

        fill_rgba(tmem + hot_off, ((const tex_t *)&hot_tex)->L.size, 255, 0, 0, 255);
        fill_rgba(tmem + pg * 2, ((const tex_t *)&prot_tex)->L.size, 255, 0, 0, 255);
        memset(tmem + pg * 4, 0, ((const tex_t *)&ft_tex)->L.size);

        P(nvnTexturePoolRegisterTexture)(&tex_pool, 1, &hot_tex, NULL);
        P(nvnTexturePoolRegisterTexture)(&tex_pool, 2, &prot_tex, NULL);
        P(nvnTexturePoolRegisterTexture)(&tex_pool, 3, &ft_tex, NULL);

        // Helper block to record a draw that samples descriptor ID `tid` into `dst_rt` and copies to `output + out_off`.
        NVNcommandHandle (^rec_sample)(NVNtexture *, int, unsigned, int) = ^NVNcommandHandle(NVNtexture *dst_rt, int tid, unsigned out_off, int bind_tex) {
            P(nvnCommandBufferBeginRecording)(&command);
            const NVNtexture *ca[] = {dst_rt}; const float vp[] = {0, 0, W, H}, blk[] = {0, 0, 0, 1};
            P(nvnCommandBufferSetRenderTargets)(&command, 1, ca, NULL, NULL, NULL);
            P(nvnCommandBufferSetViewports)(&command, 0, 1, vp); P(nvnCommandBufferSetScissor)(&command, 0, 0, W, H);
            P(nvnCommandBufferClearColor)(&command, 0, blk, 15);
            P(nvnCommandBufferBindProgram)(&command, &sample_prog, 3);
            if (bind_tex) P(nvnCommandBufferBindTexture)(&command, NVN_SHADER_STAGE_FRAGMENT, 0, (NVNtextureHandle)tid);
            P(nvnCommandBufferDrawArrays)(&command, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
            P(nvnCommandBufferCopyTextureToBuffer)(&command, dst_rt, NULL, &region, output + out_off, 0);
            return P(nvnCommandBufferEndRecording)(&command);
        };

        // Warm up hot_tex: initial upload + 4 neighbor-only writes on page 0 to demote edge0 into g_pkg_hot.
        submit(0, rec_sample(&rt0, 1, 0, 1), &sync); finish(&sync);
        CHECK(pixels(0, 255, 0, 0), "hot-edge texture initial sample is red");
        for (int w = 0; w < 4; w++) {
            tmem[0] ^= 0x11;
            submit(0, rec_sample(&rt0, 1, 0, 1), &sync); finish(&sync);
        }
        NvPkg *hot_pk = (NvPkg *)tex_get(((const tex_t *)&hot_tex)->serial);
        CHECK(hot_pk && (hot_pk->hot_edge & 1) != 0 && hot_pk->hot_pos != 0, "hot-edge texture demoted edge0 into g_pkg_hot");

        // Warm up prot_tex and bindless pool_gpu entries for tids 1 and 2 so both direct and bindless caches are live.
        submit(0, rec_sample(&rt0, 2, 0, 1), &sync); finish(&sync);
        CHECK(pixels(0, 255, 0, 0), "protected texture initial sample is red");
        P(nvnQueueFinish)(&queues[0]); P(nvnQueueFinish)(&queues[1]);

        uint64_t (^pool_rid_of)(int) = ^uint64_t(int tid) {
            __unsafe_unretained id<MTLBuffer> pb = nil;
            os_unfair_lock_lock(&g_rmu);
            pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &pb);
            os_unfair_lock_unlock(&g_rmu);
            return pb ? ((const uint64_t *)((const uint8_t *)pb.contents + DMSH_POOL_HEAD))[tid] : 0;
        };

        // Test hot-edge coalescing with partial uploads both enabled (1) and disabled (0).
        int saved_partial = g_partial_upload_on;
        for (int part_mode = 1; part_mode >= 0; part_mode--) {
            g_partial_upload_on = part_mode;
            fill_rgba(tmem + hot_off, ((const tex_t *)&hot_tex)->L.size, 255, 0, 0, 255);
            // Independent submission to re-upload RED and re-demote edge0 into g_pkg_hot with cached g_treg[1].view.
            submit(0, rec_sample(&rt0, 1, 0, 1), &sync); finish(&sync);
            for (int w = 0; w < 4; w++) {
                tmem[0] ^= 0x11;
                submit(0, rec_sample(&rt0, 1, 0, 1), &sync); finish(&sync);
            }
            P(nvnQueueFinish)(&queues[0]);
            CHECK(hot_pk && (hot_pk->hot_edge & 1) != 0 && g_treg[1].view != NULL, "hot-edge demoted and descriptor view cached before coalescing");

            NVNcommandHandle h1 = rec_sample(&rt0, 1, 0, 1);
            NVNcommandHandle h2 = rec_sample(&rt1, 1, BYTES, 0);   // inherits bound tid 1, also exercises args_sync_dirty
            uint8_t *l1 = nvn_rec_linear(h1, NULL), *l2 = nvn_rec_linear(h2, NULL);
            memset(memory + OUTPUT, 0x5a, BYTES * 2);

            pthread_mutex_lock(&g_sub_mu);
            mtl_sub_begin(); nvn_ft_poll(); state_reset(); memset(&R, 0, sizeof R);
            uint64_t rid_before = pool_rid_of(1);
            CHECK(g_treg[1].sampled_pkg != 0 && rid_before != 0, "hot-edge descriptor tracked in bindless sampled pool");
            mtl_exec(l1);
            CHECK(mtl_sub_can_coalesce(0), "first hot-edge list is coalescable");

            // Overwrite hot-edge texture bytes on the unprotected page after mtl_sub_begin()'s poll.
            uint64_t flt0, unp0, flt1, unp1;
            nvn_dirty_stats(&flt0, &unp0);
            fill_rgba(tmem + hot_off, ((const tex_t *)&hot_tex)->L.size, 0, 255, 0, 255);
            nvn_dirty_stats(&flt1, &unp1);
            CHECK(flt1 == flt0, "write to demoted hot-edge page caused zero faults");

            mtl_sub_coalesce_step(0, 1, 0, 1);
            nvn_ft_poll();
            uint64_t rid_after = pool_rid_of(1);
            mtl_exec(l2);
            uint64_t f = mtl_sub_commit();
            pthread_mutex_unlock(&g_sub_mu);
            CHECK(mtl_wait(f, 5000000000ull), "coalesced hot-edge submission completed");
            CHECK(rid_after != 0 && rid_after != rid_before,
                  part_mode ? "coalesced hot-edge write updated bindless pool RID (partial=1)" : "coalesced hot-edge write updated bindless pool RID (partial=0)");
            CHECK(pixels(0, 255, 0, 0) && pixels(BYTES, 0, 255, 0),
                  part_mode ? "coalesced submission 1 read red and submission 2 read green from hot edge (partial=1)"
                            : "coalesced submission 1 read red and submission 2 read green from hot edge (partial=0)");
            free(l1); free(l2);
        }
        g_partial_upload_on = saved_partial;

        // Case B: protected-page write to a texture already resolved by submission 1 in the same coalesced Metal submission.
        {
            fill_rgba(tmem + pg * 2, ((const tex_t *)&prot_tex)->L.size, 255, 0, 0, 255);
            submit(0, rec_sample(&rt0, 2, 0, 1), &sync); finish(&sync);
            P(nvnQueueFinish)(&queues[0]);
            NVNcommandHandle h1 = rec_sample(&rt0, 2, 0, 1);
            NVNcommandHandle h2 = rec_sample(&rt1, 2, BYTES, 0);
            uint8_t *l1 = nvn_rec_linear(h1, NULL), *l2 = nvn_rec_linear(h2, NULL);
            memset(memory + OUTPUT, 0x5a, BYTES * 2);

            pthread_mutex_lock(&g_sub_mu);
            mtl_sub_begin(); nvn_ft_poll(); state_reset(); memset(&R, 0, sizeof R);
            uint64_t rid_before = pool_rid_of(2);
            mtl_exec(l1);
            CHECK(mtl_sub_can_coalesce(0), "first protected-texture list is coalescable");
            fill_rgba(tmem + pg * 2, ((const tex_t *)&prot_tex)->L.size, 0, 0, 255, 255);
            mtl_sub_coalesce_step(0, 1, 0, 1);
            nvn_ft_poll();
            uint64_t rid_after = pool_rid_of(2);
            mtl_exec(l2);
            uint64_t f = mtl_sub_commit();
            pthread_mutex_unlock(&g_sub_mu);
            CHECK(mtl_wait(f, 5000000000ull), "coalesced protected-texture submission completed");
            CHECK(rid_after != 0 && rid_after != rid_before, "coalesced protected write updated bindless pool RID");
            CHECK(pixels(0, 255, 0, 0) && pixels(BYTES, 0, 0, 255), "coalesced submission 1 read red and submission 2 read blue from protected texture");
            free(l1); free(l2);
        }

        // Case C: DM_NVN_DIRTY_UPLOAD (nvn_ft_poll) texture written by CPU between coalesced guest submissions.
        {
            NVNcommandHandle h1 = rec_sample(&rt0, 3, 0, 1);
            NVNcommandHandle h2 = rec_sample(&rt1, 3, BYTES, 0);
            uint8_t *l1 = nvn_rec_linear(h1, NULL), *l2 = nvn_rec_linear(h2, NULL);
            memset(memory + OUTPUT, 0x5a, BYTES * 2);

            pthread_mutex_lock(&g_sub_mu);
            mtl_sub_begin(); nvn_ft_poll(); state_reset(); memset(&R, 0, sizeof R);
            mtl_exec(l1);
            CHECK(mtl_sub_can_coalesce(0), "first dirty-upload list is coalescable");
            fill_rgba(tmem + pg * 4, ((const tex_t *)&ft_tex)->L.size, 255, 255, 0, 255);
            mtl_sub_coalesce_step(0, 1, 0, 1);
            nvn_ft_poll();
            mtl_exec(l2);
            uint64_t f = mtl_sub_commit();
            pthread_mutex_unlock(&g_sub_mu);
            CHECK(mtl_wait(f, 5000000000ull), "coalesced dirty-upload submission completed");
            CHECK(pixels_rgba(0, 0, 0, 0, 0) && pixels(BYTES, 255, 255, 0), "coalesced submission 2 saw CPU write promoted by nvn_ft_poll");
            free(l1); free(l2);
        }

        // Case D: real nq_worker still coalesces two guest submissions into one Metal submission when g_pkg_hot_live > 0.
        {
            fill_rgba(tmem + hot_off, ((const tex_t *)&hot_tex)->L.size, 255, 0, 0, 255);
            submit(0, rec_sample(&rt0, 1, 0, 1), &sync); finish(&sync);
            for (int w = 0; w < 4; w++) {
                tmem[0] ^= 0x11;
                submit(0, rec_sample(&rt0, 1, 0, 1), &sync); finish(&sync);
            }
            CHECK(hot_pk && (hot_pk->hot_edge & 1) != 0 && hot_pk->hot_pos != 0, "hot edge still demoted before real queue coalescing check");
            NVNcommandHandle ha = rec_sample(&rt0, 1, 0, 1);
            NVNcommandHandle hb = rec_sample(&rt1, 1, BYTES, 1);
            memset(memory + OUTPUT, 0x5a, BYTES * 2);
            uint64_t f0 = mtl_last_fence();
            nvn_queue_test_hold(1);
            P(nvnQueueSubmitCommands)(&queues[0], 1, &ha);
            P(nvnQueueSubmitCommands)(&queues[0], 1, &hb);
            P(nvnSyncInitialize)(&sync, &device);
            P(nvnQueueFenceSync)(&queues[0], &sync, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
            nvn_queue_test_hold(0);
            finish(&sync);
            CHECK(mtl_last_fence() == f0 + 1, "real nq_worker coalesced two guest submissions into one Metal submission with live hot edge");
            CHECK(pixels(0, 255, 0, 0) && pixels(BYTES, 255, 0, 0), "real coalesced submissions rendered hot-edge texture");
        }

        // Case E: ended render pass with shader writes clears g_pass_swrite and stays coalescable;
        // an open render pass with shader writes still blocks coalescing.
        {
            pthread_mutex_lock(&g_sub_mu);
            mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
            R.rt.n = 1; R.rt.color[0] = (const tex_t *)&rt0; R.has_rt = 1;
            id<MTL4RenderCommandEncoder> enc = rp_begin_ex(0);
            CHECK(enc != nil, "opened render pass for g_pass_swrite coalescing check");
            g_pass_swrite = 1;
            CHECK(!mtl_sub_can_coalesce(0), "open render pass with shader writes still blocks coalescing");
            rp_end();
            CHECK(g_pass_swrite == 0 && mtl_sub_can_coalesce(0), "ended render pass clears g_pass_swrite and allows coalescing");
            g_rp_wrote_buf = 1; g_game_barrier = 0;
            mtl_sub_coalesce_step(0, 0, 0, 1);
            CHECK((g_game_barrier & GAME_BARRIER_FULL) != 0, "new coalesced job after ended buffer-writing pass arms full consumer barrier");
            g_rp_wrote_buf = 0;
            uint64_t f = mtl_sub_commit();
            pthread_mutex_unlock(&g_sub_mu);
            CHECK(mtl_wait(f, 5000000000ull), "g_pass_swrite coalescing check submission completed");
        }

        P(nvnQueueFinish)(&queues[0]); P(nvnQueueFinish)(&queues[1]);
        mtl_reg_tex(1, NULL, NULL); mtl_reg_tex(2, NULL, NULL); mtl_reg_tex(3, NULL, NULL);
        P(nvnTextureFinalize)(&rt0); P(nvnTextureFinalize)(&rt1);
        P(nvnTextureFinalize)(&hot_tex); P(nvnTextureFinalize)(&prot_tex); P(nvnTextureFinalize)(&ft_tex);
        P(nvnTexturePoolFinalize)(&tex_pool);
        P(nvnProgramFinalize)(&sample_prog);
        P(nvnMemoryPoolFinalize)(&tpool);
        mtl_drain();
        munmap(tmem, tpool_len);
    }

    P(nvnQueueFinish)(&queues[0]); P(nvnQueueFinish)(&queues[1]);
    P(nvnProgramFinalize)(&reused); P(nvnProgramFinalize)(&stable_red); P(nvnProgramFinalize)(&stable_green);
    P(nvnTextureFinalize)(&target); P(nvnTextureFinalize)(&replacement); P(nvnCommandBufferFinalize)(&command);
    P(nvnBufferFinalize)(&buffer); P(nvnEventFinalize)(&event); P(nvnMemoryPoolFinalize)(&pool);
    P(nvnQueueFinalize)(&queues[0]); P(nvnQueueFinalize)(&queues[1]); P(nvnDeviceFinalize)(&device); free(memory);
    printf("queue lifetime: %d checks, %d failed\n", checks, failures); return failures != 0;
} }
