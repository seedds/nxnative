// Read back all three attachment planes after production replay, with lookahead disabled.
// Compare store elision against an interleaved store-all control and literal pixel values.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
static unsigned width=8, height=8, repeats=1;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static tex_t color = {.magic=MAGIC('T','E','X',0), .serial=99501};
static tex_t depth = {.magic=MAGIC('T','E','X',0), .serial=99502};
static prog_t program = {.serial=99503};
static prog_t remapped_program = {.serial=99504};
static prog_t no_color_program = {.serial=99505};
enum { MASKED_COLOR = 8, REMAPPED_COLOR, NO_COLOR_OUTPUT, READONLY_SBUFP, MODE_COUNT };
static void seed(void) {
    MTL4RenderPassDescriptor *p=[MTL4RenderPassDescriptor new];
    p.colorAttachments[0].texture=tex_mtl(&color);
    p.colorAttachments[0].loadAction=MTLLoadActionClear;
    p.colorAttachments[0].storeAction=MTLStoreActionStore;
    p.colorAttachments[0].clearColor=MTLClearColorMake(0,0,0,1);
    p.depthAttachment.texture=p.stencilAttachment.texture=tex_mtl(&depth);
    p.depthAttachment.loadAction=p.stencilAttachment.loadAction=MTLLoadActionClear;
    p.depthAttachment.storeAction=p.stencilAttachment.storeAction=MTLStoreActionStore;
    p.depthAttachment.clearDepth=.75; p.stencilAttachment.clearStencil=0x2d;
    enc_r_end(enc_r_begin(p));
}
typedef struct { uint8_t color[256]; float depth[64]; uint8_t stencil[64]; uint64_t saved; double gpu_ms, wall_ms; } result;
enum { NOTHING, UNBIND, OTHER_TARGETS };   // what follows the draw in the list
static result run_then(int mode, int next) {
    static uint64_t frame; uint64_t started=bp_now(); mtl_set_frame(++frame);
    state_reset(); memset(&R,0,sizeof R); mtl_sub_begin(); seed();
    S.ds=(ds_st){.dt=1,.dw=mode==1||mode==7||mode==MASKED_COLOR,.df=NVN_DEPTH_FUNC_LESS,.st=mode==2,
        .sf_f=NVN_STENCIL_FUNC_ALWAYS,.sf_b=NVN_STENCIL_FUNC_ALWAYS,
        .fail_f=NVN_STENCIL_OP_KEEP,.zfail_f=NVN_STENCIL_OP_KEEP,.zpass_f=NVN_STENCIL_OP_REPLACE,
        .fail_b=NVN_STENCIL_OP_KEEP,.zfail_b=NVN_STENCIL_OP_KEEP,.zpass_b=NVN_STENCIL_OP_REPLACE};
    S.st_ref[0]=S.st_ref[1]=0x36;
    S.st_vmask[0]=S.st_vmask[1]=S.st_wmask[0]=S.st_wmask[1]=255;
    if (mode==MASKED_COLOR || mode==REMAPPED_COLOR) S.chmask.mask&=~0xfu;
    struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr next_h; p_set_rt next; op_hdr end; } code={0};
    code.rt_h=(op_hdr){OP_SET_RT,sizeof(op_hdr)+sizeof(p_set_rt)};
    code.rt=(p_set_rt){.n=1,.depth=&depth}; code.rt.color[0]=&color;
    code.pr_h=(op_hdr){OP_BIND_PROGRAM,sizeof(op_hdr)+sizeof(p_bind_program)};
    code.pr=(p_bind_program){mode==REMAPPED_COLOR?&remapped_program:mode==NO_COLOR_OUTPUT?&no_color_program:&program,3};
    code.draw_h=(op_hdr){OP_DRAW,sizeof(op_hdr)+sizeof(p_draw)};
    code.draw=(p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES,0,3}; code.next_h=code.end=(op_hdr){OP_END,sizeof(op_hdr)};
    if (next) code.next_h=(op_hdr){OP_SET_RT,sizeof(op_hdr)+sizeof(p_set_rt)};
    if (next==OTHER_TARGETS) code.next.depth=&depth;
    uint64_t before=g_udc_saved_bytes;
    if (mode==3) { // A pending clear changes the backing planes even when the later draw does not.
        R.has_rt=1; R.rt=code.rt;
        R.clear_d=R.clear_s=1; R.cd=.625; R.cs=0x63;
    }
    for (unsigned i=0;i<repeats;i++) {
        if (mode==REMAPPED_COLOR) {
            // Supply the feedback planner's outputs. The specialized fragment exports physical 0 for guest slot 1.
            static const uint8_t lmap[8]={1,255,255,255,255,255,255,255};
            g_pso_lmap=lmap;
            g_pso_fsfn=prog_get(&remapped_program)->sh[1]->fn;
        }
        mtl_exec((const uint8_t *)&code);
        if (mode>=4 && mode<=7) { // Unknown writable aliases must force stores, even with read-only depth state.
            NvProg *alias=[NvProg new]; alias->sh[1]=[NvShader new];
            alias->sh[1]->rf.color_mask=1; alias->sh[1]->rf.nb=1;
            int kinds[]={NVN_RB_IMG,NVN_RB_SBUFP,NVN_RB_SBUFU};
            alias->sh[1]->rf.b[0]=(nvn_rbind){.kind=kinds[(mode-4)%3],.rw=1}; udc_note_draw(alias, 1);
        } else if (mode==READONLY_SBUFP) { // Read-only SBUFP (sb_ro bit set) must not force unwritten plane stores.
            NvProg *ro=[NvProg new]; ro->sh[1]=[NvShader new];
            ro->sh[1]->rf.color_mask=1; ro->sh[1]->rf.nb=1; ro->sh[1]->sb_ro=1u;
            ro->sh[1]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=0,.rw=1}; udc_note_draw(ro, 1);
        }
        rp_end();
    }
    id<MTLBuffer> b[3]; b[0]=[g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    b[1]=[g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    b[2]=[g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
    if(!b[0]||!b[1]||!b[2]) { fprintf(stderr,"readback buffers: out of memory\n"); abort(); }
    [blit() copyFromTexture:tex_mtl(&color) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:b[0] destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
    [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:b[1] destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256 options:MTLBlitOptionDepthFromDepthStencil];
    [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:b[2] destinationOffset:0 destinationBytesPerRow:8 destinationBytesPerImage:64 options:MTLBlitOptionStencilFromDepthStencil];
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull),"GPU submission completes");
    CHECK(!mtl_last_commit_error(),"GPU submission has no error");
    result r={0}; memcpy(r.color,b[0].contents,256); memcpy(r.depth,b[1].contents,256); memcpy(r.stencil,b[2].contents,64);
    r.saved=g_udc_saved_bytes-before; r.gpu_ms=mtl_gpu_ms(frame); r.wall_ms=(bp_now()-started)/1e6; return r;
}
// An attachment opened without its contents (pass_unused_load_mask) must never be read or written later in the same pass:
// in-list scans see across no-op ops and leading target prefixes (keeping one pass), and g_rp.unused_dc splits the pass
// cleanly if a coalesced submission later touches an unloaded attachment (keeping one pass when usage stays unchanged).
// Everything goes through the real NVN calls and the real queue; only nvn_queue_test_hold makes two submits wait together.
#define P(name) ((NVNT_##name)nvn_lookup(#name))
enum { PW = 64, PH = 64, PBYTES = PW * PH * 4, OTHER = 128, POOL_BYTES = 8 << 20, COLOR_OFF = 0x200000, DEPTH_OFF = 0x280000, OUT_OFF = 0x300000, COLOR2_OFF = 0x380000, DEPTH2_OFF = 0x480000 };
static NVNdevice nv_device; static NVNqueue nv_queue; static NVNmemoryPool nv_pool; static NVNcommandBuffer nv_cmd;
static NVNtexture nv_color, nv_depth, other_color, other_depth; static NVNprogram nv_green, nv_red; static uint8_t *nv_memory; static NVNbufferAddress nv_out;
static void need(int ok, const char *what) { if (!ok) { fprintf(stderr, "FAIL: setup: %s\n", what); exit(2); } }
static void nv_submit(int n, const NVNcommandHandle *h) { P(nvnQueueSubmitCommands)(&nv_queue, n, h); P(nvnQueueFlush)(&nv_queue); }
static void nv_finish(void) {
    NVNsync sync; P(nvnSyncInitialize)(&sync, &nv_device);
    P(nvnQueueFenceSync)(&nv_queue, &sync, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0); P(nvnQueueFlush)(&nv_queue);
    NVNsyncWaitResult r = P(nvnSyncWait)(&sync, 5000000000ull); P(nvnSyncFinalize)(&sync);
    need(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "the submission completes");
    need(!mtl_last_commit_error(), "the submission has no error");
}
static void nv_targets(const NVNtexture *c, const NVNtexture *d) { P(nvnCommandBufferSetRenderTargets)(&nv_cmd, 1, &c, NULL, d, NULL); }
static void nv_begin(const NVNtexture *c, const NVNtexture *d, int size) {   // each list sets its own targets, viewport and scissor, as games do
    P(nvnCommandBufferBeginRecording)(&nv_cmd); nv_targets(c, d);
    const float viewport[] = {0, 0, size, size}; P(nvnCommandBufferSetViewports)(&nv_cmd, 0, 1, viewport); P(nvnCommandBufferSetScissor)(&nv_cmd, 0, 0, size, size);
}
static NVNcommandHandle nv_end(void) { return P(nvnCommandBufferEndRecording)(&nv_cmd); }
static void nv_state(int color_writes, int depth_test, int depth_write, NVNdepthFunc func, int stencil_equal) {
    NVNchannelMaskState m; P(nvnChannelMaskStateSetDefaults)(&m); P(nvnChannelMaskStateSetChannelMask)(&m, 0, color_writes, color_writes, color_writes, color_writes); P(nvnCommandBufferBindChannelMaskState)(&nv_cmd, &m);
    NVNdepthStencilState s; P(nvnDepthStencilStateSetDefaults)(&s); P(nvnDepthStencilStateSetDepthTestEnable)(&s, depth_test); P(nvnDepthStencilStateSetDepthWriteEnable)(&s, depth_write); P(nvnDepthStencilStateSetDepthFunc)(&s, func);
    P(nvnDepthStencilStateSetStencilTestEnable)(&s, stencil_equal); P(nvnDepthStencilStateSetStencilFunc)(&s, NVN_FACE_FRONT_AND_BACK, NVN_STENCIL_FUNC_EQUAL);
    P(nvnCommandBufferBindDepthStencilState)(&nv_cmd, &s);
    P(nvnCommandBufferSetStencilValueMask)(&nv_cmd, NVN_FACE_FRONT_AND_BACK, 0xff); P(nvnCommandBufferSetStencilRef)(&nv_cmd, NVN_FACE_FRONT_AND_BACK, 0x2d);
}
static void nv_draw(NVNprogram *p) { P(nvnCommandBufferBindProgram)(&nv_cmd, p, 3); P(nvnCommandBufferDrawArrays)(&nv_cmd, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); }
static void nv_texture(NVNtexture *t, NVNformat format, int size, unsigned offset) {
    NVNtextureBuilder b = {0}; P(nvnTextureBuilderSetDefaults)(&b); P(nvnTextureBuilderSetDevice)(&b, &nv_device); P(nvnTextureBuilderSetTarget)(&b, NVN_TEXTURE_TARGET_2D);
    P(nvnTextureBuilderSetSize2D)(&b, size, size); P(nvnTextureBuilderSetFormat)(&b, format); P(nvnTextureBuilderSetStorage)(&b, &nv_pool, offset);
    need(P(nvnTextureInitialize)(t, &b), "texture");
}
static void nv_program(NVNprogram *p, id<MTLLibrary> lib, NSString *fragment) {
    NvProg *c = [NvProg new]; c->sh[0] = [NvShader new]; c->sh[0]->fn = [lib newFunctionWithName:@"v"];
    c->sh[1] = [NvShader new]; c->sh[1]->stage = 1; c->sh[1]->rf.color_known = 1; c->sh[1]->rf.color_mask = 1; c->sh[1]->fn = [lib newFunctionWithName:fragment];
    need(P(nvnProgramInitialize)(p, &nv_device), "program"); prog_t *t = (prog_t *)p; t->serial = nvn_new_serial(); serial_put(t->serial, c);
}
enum { LESS, GREATER, STENCIL, COLOR, SCENES };
static const char *const scene_name[] = {"depth, LESS", "depth, GREATER", "stencil", "colour beside a scissor"};
// What comes between the pass's first draw, which does not use the attachment, and the later one, which does
enum { FINISH, TWO_SUBMITS, ONE_SUBMIT, EMPTY_DISPATCH, DISPATCH_NO_PROGRAM, SKIPPED_DRAW_TEXTURE, EMPTY_CLEAR_BUFFER, DEPTH_DROPPED, WAYS };
static const char *const way_name[] = {"a finish (control)", "two submits, joined", "two lists of one submit", "an empty dispatch", "a dispatch without a program", "a DrawTexture switched off", "a ClearBuffer of 0 bytes", "the depth target unbound for a draw"};
static void later_draw(int scene) {
    nv_state(1, scene == LESS || scene == GREATER, 0, scene == GREATER ? NVN_DEPTH_FUNC_GREATER : NVN_DEPTH_FUNC_LESS, scene == STENCIL);
    if (scene == COLOR) P(nvnCommandBufferSetScissor)(&nv_cmd, 0, 0, PW / 2, PH);
    nv_draw(&nv_green);
}
static int open_pass_scene(int scene, int way, uint64_t *passes, uint64_t *loaded) {
    // The frame so far: blue, depth .75, stencil 0x2d. The triangles are at depth .5
    const float blue[] = {0, 0, 1, 1}, grey[] = {.3f, .4f, .5f, .6f};
    nv_begin(&nv_color, &nv_depth, PW); P(nvnCommandBufferClearColor)(&nv_cmd, 0, blue, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .75f, 1, 0x2d, 0xff);
    NVNcommandHandle h = nv_end(); nv_submit(1, &h); nv_finish();
    // A pass on larger targets, as every frame has: it leaves its own contents in the GPU's tile memory
    nv_begin(&other_color, &other_depth, OTHER); P(nvnCommandBufferClearColor)(&nv_cmd, 0, grey, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, scene == GREATER ? .1f : .2f, 1, 0x11, 0xff);
    nv_state(1, 1, 1, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_red); h = nv_end(); nv_submit(1, &h); nv_finish();
    // The first draw: red without a depth or stencil test, or (COLOR) depth only
    NVNcommandHandle list[2]; int lists = 1;
    nv_begin(&nv_color, &nv_depth, PW); nv_state(scene != COLOR, scene == COLOR, scene == COLOR, NVN_DEPTH_FUNC_ALWAYS, 0); nv_draw(&nv_red);
    switch (way) {
        case FINISH: case TWO_SUBMITS: case ONE_SUBMIT: list[0] = nv_end(); lists = 2; nv_begin(&nv_color, &nv_depth, PW); break;
        case EMPTY_DISPATCH: P(nvnCommandBufferDispatchCompute)(&nv_cmd, 0, 1, 1); break;
        case DISPATCH_NO_PROGRAM: P(nvnCommandBufferDispatchCompute)(&nv_cmd, 1, 1, 1); break;
        case SKIPPED_DRAW_TEXTURE: {
            const NVNdrawTextureRegion r = {0, 0, PW, PH};
            P(nvnCommandBufferSetRenderEnable)(&nv_cmd, 0); P(nvnCommandBufferDrawTexture)(&nv_cmd, 0, &r, &r); P(nvnCommandBufferSetRenderEnable)(&nv_cmd, 1); break; }
        case EMPTY_CLEAR_BUFFER: P(nvnCommandBufferClearBuffer)(&nv_cmd, nv_out, 0, 0); break;
        case DEPTH_DROPPED: nv_targets(&nv_color, NULL); nv_draw(&nv_red); nv_targets(&nv_color, &nv_depth); break;
    }
    later_draw(scene);
    list[lists - 1] = nv_end();
    uint64_t p0 = g_stat_pass, l0 = g_bw_load;
    nvn_queue_test_hold(1);
    if (way == TWO_SUBMITS || way == FINISH) {
        nv_submit(1, &list[0]);
        if (way == FINISH) { nvn_queue_test_hold(0); nv_finish(); nvn_queue_test_hold(1); }
        nv_submit(1, &list[1]);
    } else nv_submit(lists, list);
    nvn_queue_test_hold(0); nv_finish();
    *passes = g_stat_pass - p0; *loaded = g_bw_load - l0;
    const NVNcopyRegion region = {0, 0, 0, PW, PH, 1};
    P(nvnCommandBufferBeginRecording)(&nv_cmd); P(nvnCommandBufferCopyTextureToBuffer)(&nv_cmd, &nv_color, NULL, &region, nv_out, 0); h = nv_end(); nv_submit(1, &h); nv_finish();
    static const uint8_t green[4] = {0, 255, 0, 255}, red[4] = {255, 0, 0, 255}, blue8[4] = {0, 0, 255, 255};
    int wrong = 0;
    for (int y = 0; y < PH; y++) for (int x = 0; x < PW; x++)
        wrong += !!memcmp(nv_memory + OUT_OFF + (y * PW + x) * 4, scene == GREATER ? red : scene == COLOR && x >= PW / 2 ? blue8 : green, 4);
    return wrong;
}
static void open_pass_checks(id<MTLLibrary> lib) {
    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db); need(P(nvnDeviceInitialize)(&nv_device, &db), "device");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &nv_device); need(P(nvnQueueInitialize)(&nv_queue, &qb), "queue");
    need(!posix_memalign((void **)&nv_memory, getpagesize(), POOL_BYTES), "pool storage"); memset(nv_memory, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &nv_device);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, nv_memory, POOL_BYTES); P(nvnMemoryPoolBuilderSetFlags)(&pb, 0x24); need(P(nvnMemoryPoolInitialize)(&nv_pool, &pb), "memory pool");
    NVNbufferBuilder bb = {0}; NVNbuffer out; P(nvnBufferBuilderSetDefaults)(&bb); P(nvnBufferBuilderSetDevice)(&bb, &nv_device);
    P(nvnBufferBuilderSetStorage)(&bb, &nv_pool, OUT_OFF, PBYTES); need(P(nvnBufferInitialize)(&out, &bb), "readback buffer"); nv_out = P(nvnBufferGetAddress)(&out);
    static uint8_t control[1 << 18];
    need(P(nvnCommandBufferInitialize)(&nv_cmd, &nv_device), "command buffer"); P(nvnCommandBufferAddCommandMemory)(&nv_cmd, &nv_pool, 0, COLOR_OFF); P(nvnCommandBufferAddControlMemory)(&nv_cmd, control, sizeof control);
    nv_texture(&nv_color, NVN_FORMAT_RGBA8, PW, COLOR_OFF); nv_texture(&nv_depth, NVN_FORMAT_DEPTH32F_STENCIL8, PW, DEPTH_OFF);
    nv_texture(&other_color, NVN_FORMAT_RGBA8, OTHER, COLOR2_OFF); nv_texture(&other_depth, NVN_FORMAT_DEPTH32F_STENCIL8, OTHER, DEPTH2_OFF);
    nv_program(&nv_green, lib, @"green"); nv_program(&nv_red, lib, @"f");
    for (int scene = 0; scene < SCENES; scene++) for (int way = 0; way < WAYS; way++) {
        uint64_t passes, loaded; int wrong = open_pass_scene(scene, way, &passes, &loaded);
        checks++; failed += wrong != 0;
        printf("%s: %-24s %-36s wrong pixels %4d of %d, passes %llu, loaded %llu bytes\n", wrong ? "FAIL" : "ok  ", scene_name[scene], way_name[way], wrong, PW * PH, (unsigned long long)passes, (unsigned long long)loaded);
        // In-list continuations stay in one pass; finish, error-skipped dispatch, and coalesced submits that begin using an unloaded attachment split cleanly into two
        if (way == ONE_SUBMIT || way == EMPTY_DISPATCH || way == SKIPPED_DRAW_TEXTURE || way == EMPTY_CLEAR_BUFFER || way == DEPTH_DROPPED)
            CHECK(passes == 1, "in-list continuation stays in one render pass");
        else
            CHECK(passes == 2, "finish, failed dispatch, or coalesced unloaded-attachment use splits into two passes");
    }
    // Two coalesced submits that both leave depth/stencil unused stay in one pass and still elide the depth/stencil loads
    {
        const float blue[] = {0, 0, 1, 1}, grey[] = {.3f, .4f, .5f, .6f};
        nv_begin(&nv_color, &nv_depth, PW); P(nvnCommandBufferClearColor)(&nv_cmd, 0, blue, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .75f, 1, 0x2d, 0xff);
        NVNcommandHandle h = nv_end(); nv_submit(1, &h); nv_finish();
        nv_begin(&other_color, &other_depth, OTHER); P(nvnCommandBufferClearColor)(&nv_cmd, 0, grey, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .2f, 1, 0x11, 0xff);
        nv_state(1, 1, 1, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_red); h = nv_end(); nv_submit(1, &h); nv_finish();
        NVNcommandHandle l0, l1;
        nv_begin(&nv_color, &nv_depth, PW); nv_state(1, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 0); nv_draw(&nv_red); l0 = nv_end();
        nv_begin(&nv_color, &nv_depth, PW); nv_state(1, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 0); P(nvnCommandBufferSetScissor)(&nv_cmd, 0, 0, PW / 2, PH); nv_draw(&nv_green); l1 = nv_end();
        uint64_t p0 = g_stat_pass, b0 = g_bw_load;
        nvn_queue_test_hold(1); nv_submit(1, &l0); nv_submit(1, &l1); nvn_queue_test_hold(0); nv_finish();
        CHECK(g_stat_pass - p0 == 1, "coalesced submits with matching unused attachments stay in one render pass");
        CHECK(g_bw_load - b0 == PBYTES, "coalesced submits with unused depth/stencil still elide depth/stencil loads");
        // Verify DRAM depth was preserved untouched by testing against .75 in a later pass
        nv_begin(&nv_color, &nv_depth, PW); nv_state(1, 1, 0, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_green); h = nv_end(); nv_submit(1, &h); nv_finish();
        const NVNcopyRegion region = {0, 0, 0, PW, PH, 1};
        P(nvnCommandBufferBeginRecording)(&nv_cmd); P(nvnCommandBufferCopyTextureToBuffer)(&nv_cmd, &nv_color, NULL, &region, nv_out, 0); h = nv_end(); nv_submit(1, &h); nv_finish();
        static const uint8_t green[4] = {0, 255, 0, 255};
        int wrong = 0; for (int i = 0; i < PW * PH; i++) wrong += !!memcmp(nv_memory + OUT_OFF + i * 4, green, 4);
        CHECK(wrong == 0, "DRAM depth preserved across coalesced pass with elided depth load");
    }
    // A coalesced submit that issues a scissored ClearColor (clear_color_tri -> rp_begin) after a depth-only pass with color DontCare splits cleanly and preserves pixels outside the scissor
    {
        const float blue[] = {0, 0, 1, 1}, green_f[] = {0, 1, 0, 1}, grey[] = {.3f, .4f, .5f, .6f};
        nv_begin(&nv_color, &nv_depth, PW); P(nvnCommandBufferClearColor)(&nv_cmd, 0, blue, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .75f, 1, 0x2d, 0xff);
        NVNcommandHandle h = nv_end(); nv_submit(1, &h); nv_finish();
        nv_begin(&other_color, &other_depth, OTHER); P(nvnCommandBufferClearColor)(&nv_cmd, 0, grey, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .2f, 1, 0x11, 0xff);
        nv_state(1, 1, 1, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_red); h = nv_end(); nv_submit(1, &h); nv_finish();
        NVNcommandHandle l0, l1;
        nv_begin(&nv_color, &nv_depth, PW); nv_state(0, 1, 1, NVN_DEPTH_FUNC_ALWAYS, 0); nv_draw(&nv_red); l0 = nv_end();
        nv_begin(&nv_color, &nv_depth, PW); P(nvnCommandBufferSetScissor)(&nv_cmd, 0, 0, PW / 2, PH); P(nvnCommandBufferClearColor)(&nv_cmd, 0, green_f, 15); l1 = nv_end();
        nvn_queue_test_hold(1); nv_submit(1, &l0); nv_submit(1, &l1); nvn_queue_test_hold(0); nv_finish();
        const NVNcopyRegion region = {0, 0, 0, PW, PH, 1};
        P(nvnCommandBufferBeginRecording)(&nv_cmd); P(nvnCommandBufferCopyTextureToBuffer)(&nv_cmd, &nv_color, NULL, &region, nv_out, 0); h = nv_end(); nv_submit(1, &h); nv_finish();
        static const uint8_t green[4] = {0, 255, 0, 255}, blue8[4] = {0, 0, 255, 255};
        int wrong = 0;
        for (int y = 0; y < PH; y++) for (int x = 0; x < PW; x++)
            wrong += !!memcmp(nv_memory + OUT_OFF + (y * PW + x) * 4, x < PW / 2 ? green : blue8, 4);
        CHECK(wrong == 0, "coalesced scissored ClearColor preserves pixels beside scissor after elided color load");
    }
    // A 64-draw pass (> 32 draws / > 128 ops) that leaves depth/stencil unused still elides depth/stencil loads,
    // while a 64-draw pass whose final draw uses depth keeps the depth load and produces exact pixels.
    for (int use_last_depth = 0; use_last_depth < 2; use_last_depth++) {
        const float blue[] = {0, 0, 1, 1}, grey[] = {.3f, .4f, .5f, .6f};
        nv_begin(&nv_color, &nv_depth, PW); P(nvnCommandBufferClearColor)(&nv_cmd, 0, blue, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .75f, 1, 0x2d, 0xff);
        NVNcommandHandle h = nv_end(); nv_submit(1, &h); nv_finish();
        nv_begin(&other_color, &other_depth, OTHER); P(nvnCommandBufferClearColor)(&nv_cmd, 0, grey, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .2f, 1, 0x11, 0xff);
        nv_state(1, 1, 1, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_red); h = nv_end(); nv_submit(1, &h); nv_finish();
        nv_begin(&nv_color, &nv_depth, PW);
        nv_state(1, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 0);
        for (int d = 0; d < 63; d++) nv_draw(&nv_red);
        if (use_last_depth) { nv_state(1, 1, 0, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_green); }
        else nv_draw(&nv_red);
        h = nv_end();
        uint64_t p0 = g_stat_pass, b0 = g_bw_load;
        nv_submit(1, &h); nv_finish();
        CHECK(g_stat_pass - p0 == 1, "64-draw pass stays in one render pass");
        if (!use_last_depth) {
            CHECK(g_bw_load - b0 == PBYTES, "64-draw pass without depth/stencil use elides depth/stencil loads");
            nv_begin(&nv_color, &nv_depth, PW); nv_state(1, 1, 0, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_green); h = nv_end(); nv_submit(1, &h); nv_finish();
        } else {
            CHECK(g_bw_load - b0 == PBYTES + (uint64_t)PW * PH * 4, "64-draw pass whose 64th draw tests depth keeps depth load");
        }
        const NVNcopyRegion region = {0, 0, 0, PW, PH, 1};
        P(nvnCommandBufferBeginRecording)(&nv_cmd); P(nvnCommandBufferCopyTextureToBuffer)(&nv_cmd, &nv_color, NULL, &region, nv_out, 0); h = nv_end(); nv_submit(1, &h); nv_finish();
        static const uint8_t green[4] = {0, 255, 0, 255};
        int wrong = 0; for (int i = 0; i < PW * PH; i++) wrong += !!memcmp(nv_memory + OUT_OFF + i * 4, green, 4);
        CHECK(wrong == 0, "64-draw pass preserves/uses DRAM depth accurately");
    }
}
static result run(int mode) { return run_then(mode, NOTHING); }
int main(int argc,char **argv) { @autoreleasepool {
    int bench=argc>1&&!strcmp(argv[1],"--bench"); if(bench) { width=1920; height=1080; repeats=32; }
    mtl_init();
    color.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D,.format=NVN_FORMAT_RGBA8,.width=width,.height=height,.depth=1,.levels=1,.samples=1};
    depth.d=color.d; depth.d.format=NVN_FORMAT_DEPTH32F_STENCIL8;
    NSError *error=nil;
    id<MTLLibrary> lib=[g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;vertex float4 v(uint n[[vertex_id]]){float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)};return float4(p[n],.5,1);}\nfragment float4 f(){return float4(1,0,0,1);} fragment float4 green(){return float4(0,1,0,1);} fragment void no_color(){}" options:nil error:&error];
    CHECK(lib!=nil,"literal test shaders compile"); if (!lib) return 1;
    NvProg *pr=[NvProg new]; pr->sh[0]=[NvShader new]; pr->sh[1]=[NvShader new];
    pr->sh[0]->fn=[lib newFunctionWithName:@"v"]; pr->sh[1]->fn=[lib newFunctionWithName:@"f"];
    pr->sh[1]->stage=1; pr->sh[1]->rf.color_known=1; pr->sh[1]->rf.color_mask=1; serial_put(program.serial,pr);
    NvProg *remapped=[NvProg new]; remapped->sh[0]=pr->sh[0]; remapped->sh[1]=[NvShader new];
    remapped->sh[1]->fn=pr->sh[1]->fn; remapped->sh[1]->stage=1;
    remapped->sh[1]->rf.color_known=1; remapped->sh[1]->rf.color_mask=2; serial_put(remapped_program.serial,remapped);
    NvProg *no_color=[NvProg new]; no_color->sh[0]=pr->sh[0]; no_color->sh[1]=[NvShader new];
    no_color->sh[1]->fn=[lib newFunctionWithName:@"no_color"]; no_color->sh[1]->stage=1;
    no_color->sh[1]->rf.color_known=1; serial_put(no_color_program.serial,no_color);
    for (int case_id=0;case_id<(bench?12:MODE_COUNT);case_id++) {
        int mode=bench?0:case_id;
        result on=run(mode);
        int good=1; for(int i=0;i<64;i++) {
            uint8_t red[4]={255,0,0,255}, black[4]={0,0,0,255};
            good &= !memcmp(on.color+4*i,mode==MASKED_COLOR||mode==NO_COLOR_OUTPUT?black:red,4);
            good &= on.depth[i]==(mode==1||mode==7||mode==MASKED_COLOR?.5f:mode==3?.625f:.75f);
            good &= on.stencil[i]==(mode==2?0x36:mode==3?0x63:0x2d);
        }
        CHECK(good,"all 64 pixels match hand-computed color/depth/stencil");
        static const uint8_t saved_per_pixel[MODE_COUNT]={5,1,4,[MASKED_COLOR]=5,[REMAPPED_COLOR]=5,[NO_COLOR_OUTPUT]=9,[READONLY_SBUFP]=5};
        uint64_t want=(uint64_t)width*height*repeats*saved_per_pixel[mode];
        CHECK(on.saved==want,"only provably unchanged planes skip their store");
        printf("mode %d: saved %llu bytes, expected %llu\n",mode,(unsigned long long)on.saved,(unsigned long long)want);
        if(bench) printf("BENCH trial %d on_gpu_ms %.6f on_wall_ms %.6f saved_mb %.3f\n",case_id,on.gpu_ms,on.wall_ms,on.saved/1e6);
    }
    if (!bench) {
        // Verify load elision (g_bw_load): unused attachments and opaque fullscreen-triangle first draws skip DRAM tile loads while preserving pixels,
        // both when the pass ends inside its command list (unbind, other targets) and when it ends at OP_END (backed by g_rp.unused_dc if coalesced).
        static const struct { int next; uint64_t loaded; const char *name; } ends[] = {{UNBIND, 256, "an unbind"}, {OTHER_TARGETS, 256, "other targets"}, {NOTHING, 256, "the end of the list"}};
        for (int i = 0; i < 3; i++) {
            uint64_t l0 = g_bw_load;
            result r_nc = run_then(NO_COLOR_OUTPUT, ends[i].next); uint64_t loaded = g_bw_load - l0;
            printf("depth-only draw, then %s: loaded %llu bytes, expected %llu\n", ends[i].name, (unsigned long long)loaded, (unsigned long long)ends[i].loaded);
            CHECK(loaded == ends[i].loaded, "unused color and stencil attachments skip DRAM tile loads (only read depth loads)");
            CHECK(r_nc.color[0] == 0 && r_nc.color[3] == 255 && r_nc.stencil[0] == 0x2d, "unused DontCare load+store preserves DRAM color and stencil");
        }

        // Coalesced second command list and zero-sized mid-pass dispatch: an 8x8 green image receiving a no-color draw
        // followed by a half-width red draw must preserve all 32 untouched green pixels (splitting cleanly on coalesced
        // color use via g_rp.unused_dc, and staying in one pass across a zero-sized mid-pass dispatch).
        for (int scenario = 0; scenario < 2; scenario++) {
            static uint64_t f_coal = 950; mtl_set_frame(++f_coal);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
            MTL4RenderPassDescriptor *gp = [MTL4RenderPassDescriptor new];
            gp.colorAttachments[0].texture = tex_mtl(&color);
            gp.colorAttachments[0].loadAction = MTLLoadActionClear;
            gp.colorAttachments[0].storeAction = MTLStoreActionStore;
            gp.colorAttachments[0].clearColor = MTLClearColorMake(0, 1, 0, 1);
            gp.depthAttachment.texture = gp.stencilAttachment.texture = tex_mtl(&depth);
            gp.depthAttachment.loadAction = gp.stencilAttachment.loadAction = MTLLoadActionClear;
            gp.depthAttachment.storeAction = gp.stencilAttachment.storeAction = MTLStoreActionStore;
            gp.depthAttachment.clearDepth = .75; gp.stencilAttachment.clearStencil = 0x2d;
            enc_r_end(enc_r_begin(gp));

            S.ds = (ds_st){.dt = 1, .df = NVN_DEPTH_FUNC_LESS};
            uint64_t p0 = g_stat_pass;
            mtl_exec_rest(NULL, 0);
            if (scenario == 0) {
                // Two separate NQ_COMMANDS-style lists coalesced into one open render pass (normal queue lookahead).
                struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } list1 = {0};
                list1.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
                list1.rt = (p_set_rt){.n = 1, .depth = &depth}; list1.rt.color[0] = &color;
                list1.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                list1.pr = (p_bind_program){&no_color_program, 3};
                list1.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
                list1.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
                list1.end = (op_hdr){OP_END, sizeof(op_hdr)};

                struct { op_hdr sc_h; p_scissor sc; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } list2 = {0};
                list2.sc_h = (op_hdr){OP_SCISSOR, sizeof(op_hdr) + sizeof(p_scissor)};
                list2.sc = (p_scissor){0, 0, 4, 8};
                list2.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                list2.pr = (p_bind_program){&program, 3};
                list2.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
                list2.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
                list2.end = (op_hdr){OP_END, sizeof(op_hdr)};

                mtl_exec((const uint8_t *)&list1);
                CHECK(g_enc != nil && mtl_sub_can_coalesce(0), "list1 leaves pass open and coalescable");
                mtl_sub_coalesce_step(0, 1, 0, 1);
                mtl_exec((const uint8_t *)&list2);
            } else {
                // Single list with a zero-sized direct OP_DISPATCH mid-pass (no-op that leaves g_enc open).
                struct {
                    op_hdr rt_h; p_set_rt rt;
                    op_hdr pr1_h; p_bind_program pr1;
                    op_hdr draw1_h; p_draw draw1;
                    op_hdr disp_h; p_dispatch disp;
                    op_hdr sc_h; p_scissor sc;
                    op_hdr pr2_h; p_bind_program pr2;
                    op_hdr draw2_h; p_draw draw2;
                    op_hdr unb_h; p_set_rt unb;
                    op_hdr end;
                } list = {0};
                list.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
                list.rt = (p_set_rt){.n = 1, .depth = &depth}; list.rt.color[0] = &color;
                list.pr1_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                list.pr1 = (p_bind_program){&no_color_program, 3};
                list.draw1_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
                list.draw1 = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
                list.disp_h = (op_hdr){OP_DISPATCH, sizeof(op_hdr) + sizeof(p_dispatch)};
                list.disp = (p_dispatch){0, 1, 1, 0, 0};
                list.sc_h = (op_hdr){OP_SCISSOR, sizeof(op_hdr) + sizeof(p_scissor)};
                list.sc = (p_scissor){0, 0, 4, 8};
                list.pr2_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                list.pr2 = (p_bind_program){&program, 3};
                list.draw2_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
                list.draw2 = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
                list.unb_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
                list.end = (op_hdr){OP_END, sizeof(op_hdr)};
                mtl_exec((const uint8_t *)&list);
            }
            rp_end();
            CHECK(g_stat_pass == p0 + (scenario == 0 ? 2 : 1), scenario == 0 ? "coalesced list touching elided colour splits into two passes" : "zero-sized dispatch stays in one render pass");
            id<MTLBuffer> rb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:tex_mtl(&color) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "pixel-preservation submission completes");
            CHECK(!mtl_last_commit_error(), "pixel-preservation submission has no GPU error");
            const uint8_t *px = rb.contents;
            int red_px = 0, green_px = 0;
            for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
                const uint8_t *c = px + (y * 8 + x) * 4;
                if (x < 4 && c[0] == 255 && c[1] == 0 && c[2] == 0 && c[3] == 255) red_px++;
                if (x >= 4 && c[0] == 0 && c[1] == 255 && c[2] == 0 && c[3] == 255) green_px++;
            }
            CHECK(red_px == 32 && green_px == 32, scenario == 0
                ? "coalesced half-width red draw preserves all 32 untouched green pixels"
                : "zero-sized mid-pass dispatch preserves all 32 untouched green pixels");
        }

        prog_t fs_prog = {.serial = 99506};
        NvProg *fp = [NvProg new]; fp->sh[0] = [NvShader new]; fp->sh[1] = pr->sh[1];
        fp->sh[0]->fn = pr->sh[0]->fn; fp->sh[0]->stage = 0;
        fp->sh[0]->rf.fs_tri = 1 | 2 | 4 | 8;   // v(n): (-1,-1),(3,-1),(-1,3) -> CCW in NDC, z=0.5 in [0,1]
        serial_put(fs_prog.serial, fp);

        // Opaque fullscreen-triangle first draw (no depth test, full viewport/scissor) elides color load.
        // Variant 4: dt=1, df=ALWAYS, dw=0 with depth bound still elides BOTH color and depth loads while preserving DRAM depth.
        // Variant 5: fs->rf.nfc > 0 (redirectable sites present in _bf variant) still elides color load when g_fb_n == 0.
        for (int variant = 0; variant < 6; variant++) {
            static uint64_t f2 = 1000; mtl_set_frame(++f2);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            S.ds = (ds_st){0};
            if (variant == 1) S.color.blend_en = 1;            // blended -> must load
            if (variant == 2) { R.has_sc = 1; R.sc = (p_scissor){0, 0, 4, 8}; } // partial scissor -> must load
            if (variant == 3) { S.poly.cull = NVN_FACE_FRONT; S.poly.front = NVN_FRONT_FACE_CCW; } // culled -> must load
            if (variant == 4) S.ds = (ds_st){.dt = 1, .dw = 0, .df = NVN_DEPTH_FUNC_ALWAYS};
            fp->sh[1]->rf.nfc = variant == 5 ? 2 : 0;
            struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code = {0};
            code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt = (p_set_rt){.n = 1, .depth = variant == 4 ? &depth : NULL}; code.rt.color[0] = &color;
            code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr = (p_bind_program){&fs_prog, 3};
            code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            uint64_t lb = g_bw_load;
            mtl_exec((const uint8_t *)&code);
            rp_end();
            fp->sh[1]->rf.nfc = 0;
            uint64_t loaded = g_bw_load - lb;
            id<MTLBuffer> rb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            id<MTLBuffer> db = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:tex_mtl(&color) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
            if (variant == 4) [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:db destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256 options:MTLBlitOptionDepthFromDepthStencil];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "fullscreen-tri load elision submission completes");
            const uint8_t *px = rb.contents;
            if (variant == 0 || variant == 4 || variant == 5) {
                CHECK(loaded == 0, variant == 4 ? "dt=1 df=ALWAYS dw=0 elides both depth and color loads"
                                 : variant == 5 ? "fs->rf.nfc > 0 without active feedback still elides color load"
                                                : "opaque fullscreen-triangle first draw elides color attachment load");
                int all_red = 1; for (int i = 0; i < 64; i++) all_red &= (px[4*i]==255 && px[4*i+1]==0 && px[4*i+2]==0 && px[4*i+3]==255);
                CHECK(all_red, "opaque fullscreen-triangle first draw writes all 64 pixels");
                if (variant == 4) {
                    const float *dp = db.contents;
                    int all_d = 1; for (int i = 0; i < 64; i++) all_d &= (dp[i] == .75f);
                    CHECK(all_d, "dt=1 df=ALWAYS dw=0 preserves DRAM depth");
                }
            } else {
                CHECK(loaded == 256, "blended, scissored, or culled fullscreen-triangle draw keeps color load");
            }
        }

        // Verify pass_draw_used_mask_shaders ignores fs->rf.nfc (Merge-B candidates only touch attachments written in-pass)
        // and pass_unused_load_mask tracks active_mask across rt_leads (leading-target subset drops trailing unused slot).
        {
            static uint64_t f_u = 1500; mtl_set_frame(++f_u);
            tex_t color2 = color; color2.serial = 99515;
            MTLTextureDescriptor *cd2 = tex_desc(&color2, 0); cd2.usage |= MTLTextureUsageRenderTarget;
            id<MTLTexture> mc2 = [g_dev newTextureWithDescriptor:cd2];
            res_add(mc2); mtl_tex_init(&color2); serial_put(color2.serial, mc2);

            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            // Seed color2 to blue (0,0,255,255)
            R.rt = (p_set_rt){.n = 1, .color = {&color2}}; R.has_rt = 1; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 1, 1);
            rp_flush();
            S.ds = (ds_st){0};
            // Bind 2 colors (color, color2); first draw uses fs with nfc=3 writing only color0; then set_rt n=1 (rt_leads) + draw with program writing color0&1 (color1 unbound -> inactive).
            prog_t nfc_prog = {.serial = 99516};
            NvProg *np_ = [NvProg new]; np_->sh[0] = pr->sh[0]; np_->sh[1] = [NvShader new];
            np_->sh[1]->fn = pr->sh[1]->fn; np_->sh[1]->stage = 1;
            np_->sh[1]->rf.color_known = 1; np_->sh[1]->rf.color_mask = 1; np_->sh[1]->rf.nfc = 3;
            serial_put(nfc_prog.serial, np_);

            prog_t both_prog = {.serial = 99517};
            NvProg *bp_ = [NvProg new]; bp_->sh[0] = pr->sh[0]; bp_->sh[1] = [NvShader new];
            bp_->sh[1]->fn = pr->sh[1]->fn; bp_->sh[1]->stage = 1;
            bp_->sh[1]->rf.color_known = 1; bp_->sh[1]->rf.color_mask = 1; bp_->sh[1]->rf.nfc = 2;
            serial_put(both_prog.serial, bp_);

            struct {
                op_hdr rt0_h; p_set_rt rt0;
                op_hdr pr0_h; p_bind_program pr0;
                op_hdr d0_h;  p_draw d0;
                op_hdr rt1_h; p_set_rt rt1;
                op_hdr pr1_h; p_bind_program pr1;
                op_hdr d1_h;  p_draw d1;
                op_hdr end;
            } code = {0};
            code.rt0_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt0 = (p_set_rt){.n = 2, .color = {&color, &color2}};
            code.pr0_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr0 = (p_bind_program){&nfc_prog, 3};
            code.d0_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.d0 = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.rt1_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt1 = (p_set_rt){.n = 1, .color = {&color}};
            code.pr1_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr1 = (p_bind_program){&both_prog, 3};
            code.d1_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.d1 = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            uint64_t lb = g_bw_load, p0 = g_stat_pass;
            mtl_exec((const uint8_t *)&code);
            rp_end();
            uint64_t loaded = g_bw_load - lb;
            CHECK(g_stat_pass == p0 + 1, "rt_leads subset draw with unused trailing slot stays in one pass");
            CHECK(loaded == 256, "unused trailing color1 load elided despite fs->rf.nfc > 0 and rt_leads subset draw (only color0 loaded)");
            // Also verify active_mask on rt_leads: if d1 writes slot 1 (color_mask=3), rt_sub_check splits before d1,
            // and pass 1 still elides unused color1 (only color0 loaded in pass 1 and pass 2 = 512 B, never color1).
            bp_->sh[1]->rf.color_mask = 3;
            uint64_t lb2 = g_bw_load, p1 = g_stat_pass;
            mtl_exec((const uint8_t *)&code);
            rp_end();
            CHECK(g_stat_pass == p1 + 2 && g_bw_load - lb2 == 512, "rt_leads active_mask elides unused color1 on pass 1 even when rt_sub_check splits on d1");
            id<MTLBuffer> rb2 = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:mc2 sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:rb2 destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "rt_leads unused load elision submission completes");
            const uint8_t *px2 = rb2.contents;
            int all_blue = 1; for (int i = 0; i < 64; i++) all_blue &= (px2[4*i]==0 && px2[4*i+1]==0 && px2[4*i+2]==255 && px2[4*i+3]==255);
            CHECK(all_blue, "elided trailing color1 preserves its blue pixels in DRAM");
            mtl_tex_release(&color2);
        }

        // Verify depth bit 8 load elision on fullscreen-triangle first draw (dt=1, dw=1, df=ALWAYS) and fs_tri_z_ubo Z range checking.
        {
            void *zpool = NULL;
            if (posix_memalign(&zpool, (size_t)getpagesize(), 4096)) abort();
            memset(zpool, 0, 4096);
            mtl_pool_add(zpool, 4096);
            float *zub = (float *)zpool;

            NSDictionary *fzu_json = @{
                @"route": @"B", @"bindings": @[], @"vertex_inputs": @[],
                @"raster": @{@"fs_tri": @(1 | 2), @"fs_tri_z_ubo": @[@0, @8, @1.0, @1]},
            };
            prog_t fzu_prog = {.serial = 99518};
            NvProg *fzp = [NvProg new]; fzp->sh[0] = [NvShader new]; fzp->sh[1] = pr->sh[1];
            fzp->sh[0]->fn = pr->sh[0]->fn; fzp->sh[0]->stage = 0; fzp->sh[0]->depth_zero = 1;
            char rerr[128] = "";
            CHECK(nvn_refl_from_json(fzu_json, &fzp->sh[0]->rf, rerr, sizeof rerr) == 0 && (fzp->sh[0]->rf.fs_tri_z_ubo & 3u) == 3u,
                  "nvn_refl_from_json parses fs_tri_z_ubo");
            serial_put(fzu_prog.serial, fzp);

            // v=0: depth-only fullscreen tri with dt=1 dw=1 df=ALWAYS -> elides depth load and overwrites depth (0.5)
            // v=1: fs_tri_z_ubo with UBO z=0.5 (in [0,1]) -> elides color+depth loads
            // v=2: fs_tri_z_ubo with UBO z=2.0 (out of [0,1], depth_clamp=0) -> keeps color+depth loads
            for (int v = 0; v < 3; v++) {
                static uint64_t fz_id = 1600; mtl_set_frame(++fz_id);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
                S.ds = (ds_st){.dt = 1, .dw = 1, .df = NVN_DEPTH_FUNC_ALWAYS};
                zub[2] = v == 2 ? 2.0f : 0.5f;
                S.ubo[0][0] = (p_bind_buf){.stage = 0, .index = 0, .addr = (uint64_t)(uintptr_t)zub, .size = 64};
                S.ubo_set[0] = 1;
                struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code = {0};
                code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
                code.rt = v == 0 ? (p_set_rt){.n = 0, .depth = &depth} : (p_set_rt){.n = 1, .color = {&color}, .depth = &depth};
                code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                code.pr = (p_bind_program){v == 0 ? &fs_prog : &fzu_prog, 3};
                code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
                code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
                code.end = (op_hdr){OP_END, sizeof(op_hdr)};
                uint64_t lb = g_bw_load;
                mtl_exec((const uint8_t *)&code);
                rp_end();
                uint64_t loaded = g_bw_load - lb;
                id<MTLBuffer> db = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
                [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:db destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256 options:MTLBlitOptionDepthFromDepthStencil];
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "depth cover / fs_tri_z_ubo submission completes");
                const float *dp = db.contents;
                int all_half = 1; for (int i = 0; i < 64; i++) all_half &= (dp[i] == .5f);
                if (v == 0) {
                    CHECK(loaded == 0 && all_half, "depth-only fullscreen draw (dt=1 dw=1 df=ALWAYS) elides depth load and overwrites depth");
                } else if (v == 1) {
                    CHECK(loaded == 0 && all_half, "fs_tri_z_ubo with in-range UBO Z elides color and depth loads");
                } else {
                    CHECK(loaded == 512, "fs_tri_z_ubo with out-of-range UBO Z keeps color and depth loads");
                }
            }
            mtl_pool_del(zpool); free(zpool);
        }

        // Verify stage-in / indexed pos_expr fullscreen load elision (UE5 FScreenPassVS pattern + quad strip + UBO hazard).
        id<MTLLibrary> pelib = [g_dev newLibraryWithSource:
            @"#include <metal_stdlib>\nusing namespace metal;\n"
            @"struct In { float4 p [[attribute(0)]]; };\n"
            @"struct U { float4 v[4]; };\n"
            @"struct Args { constant U* u [[id(0)]]; };\n"
            @"vertex float4 vs_pe(In in [[stage_in]], constant Args& a [[buffer(0)]]) {\n"
            @"    float x = in.p.x * a.u->v[0].x + a.u->v[0].z;\n"
            @"    float y = in.p.y * a.u->v[0].y + a.u->v[0].w;\n"
            @"    return float4(x, y, in.p.z, in.p.w);\n"
            @"}\n"
            @"fragment float4 fs_pe() { return float4(1, 0, 0, 1); }\n"
            options:nil error:&error];
        CHECK(pelib != nil, "pos_expr test shaders compile");
        if (pelib) {
            void *pool = NULL;
            if (posix_memalign(&pool, (size_t)getpagesize(), 65536)) abort();
            memset(pool, 0, 65536);
            mtl_pool_add(pool, 65536);
            float *vb = (float *)pool;                        // +0x000: 4 vertices (float4 each)
            uint16_t *ib = (uint16_t *)((uint8_t *)pool + 256); // +0x100: indices
            float *ub = (float *)((uint8_t *)pool + 512);     // +0x200: UBO (scale.xy, bias.xy)
            // Triangle vertices in [0,2]^2 -> with scale=(2,2), bias=(-1,-1): (-1,-1),(3,-1),(-1,3)
            float tri_v[12] = { 0,0,0.5f,1,  2,0,0.5f,1,  0,2,0.5f,1 };
            // Strip quad vertices in [0,1]^2 -> with scale=(2,2), bias=(-1,-1): (-1,-1),(1,-1),(-1,1),(1,1)
            float quad_v[16] = { 0,0,0.5f,1,  1,0,0.5f,1,  0,1,0.5f,1,  1,1,0.5f,1 };
            uint16_t idx[4] = { 0, 1, 2, 3 };
            memcpy(ib, idx, sizeof idx);

            // Parse pos_expr through production nvn_refl_from_json as well.
            NSDictionary *pe_json = @{
                @"route": @"B",
                @"bindings": @[@{@"kind": @"cbuf", @"reg": @0, @"arg_id": @0, @"msl_name": @"vp_c3", @"msl_type": @"constant U*", @"fixed": @16}],
                @"vertex_inputs": @[@{@"location": @0, @"msl_type": @"float4"}],
                @"raster": @{@"pos_expr": @{
                    @"attr": @0, @"z_remap": @0,
                    @"ops": @[
                        @[@[@"a", @0], @[@"u", @0, @0], @[@"*"], @[@"u", @0, @8], @[@"+"]],
                        @[@[@"a", @1], @[@"u", @0, @4], @[@"*"], @[@"u", @0, @12], @[@"+"]],
                        @[@[@"a", @2]],
                        @[@[@"a", @3]],
                    ],
                }},
            };
            prog_t pe_prog = {.serial = 99507};
            NvProg *pp = [NvProg new]; pp->sh[0] = [NvShader new]; pp->sh[1] = [NvShader new];
            pp->sh[0]->fn = [pelib newFunctionWithName:@"vs_pe"]; pp->sh[0]->stage = 0; pp->sh[0]->depth_zero = 1;
            char rerr[128] = "";
            CHECK(nvn_refl_from_json(pe_json, &pp->sh[0]->rf, rerr, sizeof rerr) == 0 && pp->sh[0]->rf.pos_expr != NULL, "nvn_refl_from_json parses pos_expr");
            pp->sh[0]->ae = [pp->sh[0]->fn newArgumentEncoderWithBufferIndex:0];
            pp->sh[0]->arg_len = pp->sh[0]->ae.encodedLength;
            pp->sh[1]->fn = [pelib newFunctionWithName:@"fs_pe"]; pp->sh[1]->stage = 1;
            pp->sh[1]->rf.color_known = 1; pp->sh[1]->rf.color_mask = 1;
            serial_put(pe_prog.serial, pp);

            // 0: indexed fullscreen tri -> elides load
            // 1: UBO scale=0.5 (partial coverage) -> keeps load
            // 2: UBO pending GPU write hazard -> keeps load
            // 3: indexed fullscreen quad strip -> elides load
            // 4: indexed 3-vertex fullscreen triangle strip -> elides load
            for (int variant = 0; variant < 5; variant++) {
                static uint64_t f3 = 2000; mtl_set_frame(++f3);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
                S.ds = (ds_st){0};
                if (variant == 3) memcpy(vb, quad_v, sizeof quad_v);
                else memcpy(vb, tri_v, sizeof tri_v);
                ub[0] = variant == 1 ? 0.5f : 2.0f; ub[1] = 2.0f; ub[2] = -1.0f; ub[3] = -1.0f;
                S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x2E, .offset = 0, .stream = 0};
                S.nstream = 1; S.stream[0] = (vs_st){.stride = 16, .divisor = 0};
                S.vbuf[0] = (NVNbufferRange){.address = (uint64_t)(uintptr_t)vb, .size = 64};
                S.ubo[0][0] = (p_bind_buf){.stage = 0, .index = 0, .addr = (uint64_t)(uintptr_t)ub, .size = 64};
                S.ubo_set[0] = 1;
                if (variant == 2) pend_put((uint64_t)(uintptr_t)ub, 16, 2);
                struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw_idx draw; op_hdr end; } code = {0};
                code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
                code.rt = (p_set_rt){.n = 1}; code.rt.color[0] = &color;
                code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                code.pr = (p_bind_program){&pe_prog, 3};
                code.draw_h = (op_hdr){OP_DRAW_IDX, sizeof(op_hdr) + sizeof(p_draw_idx)};
                code.draw = (p_draw_idx){
                    .prim = (variant == 3 || variant == 4) ? NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP : NVN_DRAW_PRIMITIVE_TRIANGLES,
                    .itype = 1, .count = variant == 3 ? 4 : 3, .instances = 1,
                    .ibuf = (uint64_t)(uintptr_t)ib,
                };
                code.end = (op_hdr){OP_END, sizeof(op_hdr)};
                uint64_t lb = g_bw_load;
                mtl_exec((const uint8_t *)&code);
                rp_end();
                uint64_t loaded = g_bw_load - lb;
                id<MTLBuffer> rb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
                [blit() copyFromTexture:tex_mtl(&color) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "pos_expr load elision submission completes");
                const uint8_t *px = rb.contents;
                if (variant == 0 || variant == 3 || variant == 4) {
                    CHECK(loaded == 0, "opaque indexed pos_expr fullscreen draw elides color attachment load");
                    int all_red = 1; for (int i = 0; i < 64; i++) all_red &= (px[4*i]==255 && px[4*i+1]==0 && px[4*i+2]==0 && px[4*i+3]==255);
                    CHECK(all_red, "opaque indexed pos_expr fullscreen draw writes all 64 pixels");
                } else {
                    CHECK(loaded == 256, "partial-UBO or GPU-written-UBO pos_expr draw keeps color load");
                }
            }
        }
    }
    if (!bench) {
        // Verify invariant stencil store elision (stencil_face_may_write): EQUAL + KEEP/KEEP/REPLACE with wmask subset of rmask
        // (Unity URP SMAA BlendingWeightCalculation), NEVER + KEEP, and ALWAYS + dt=0 + zpass=KEEP cannot alter stencil bits.
        CHECK(!stencil_face_may_write(0x40, 0x40, NVN_STENCIL_FUNC_EQUAL, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_REPLACE, 0),
              "EQUAL + KEEP/KEEP/REPLACE with wmask subset of rmask is stencil-invariant");
        CHECK(stencil_face_may_write(0xff, 0x40, NVN_STENCIL_FUNC_EQUAL, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_REPLACE, 0),
              "EQUAL + REPLACE with wmask outside rmask may modify stencil");
        CHECK(!stencil_face_may_write(0xff, 0xff, NVN_STENCIL_FUNC_NEVER, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_REPLACE, NVN_STENCIL_OP_REPLACE, 1),
              "NEVER + fail=KEEP is stencil-invariant");
        CHECK(!stencil_face_may_write(0xff, 0xff, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_REPLACE, NVN_STENCIL_OP_REPLACE, NVN_STENCIL_OP_KEEP, 0),
              "ALWAYS + dt=0 + zpass=KEEP is stencil-invariant (zfail unreachable)");
        CHECK(stencil_face_may_write(0xff, 0xff, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_REPLACE, NVN_STENCIL_OP_KEEP, 1),
              "ALWAYS + dt=1 + zfail=REPLACE may modify stencil");
        for (int sv = 0; sv < 2; sv++) {
            static uint64_t fs_id = 3000; mtl_set_frame(++fs_id);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            // sv=0: SMAA-like EQUAL + KEEP/KEEP/REPLACE with rmask=wmask=0x40 -> stencil store elided (64 bytes saved)
            // sv=1: wmask=0xff > rmask=0x40 -> stencil store kept (0 bytes saved for stencil, depth 256 bytes saved)
            S.ds = (ds_st){.dt = 0, .dw = 0, .df = NVN_DEPTH_FUNC_ALWAYS, .st = 1,
                           .sf_f = NVN_STENCIL_FUNC_EQUAL, .sf_b = NVN_STENCIL_FUNC_EQUAL,
                           .fail_f = NVN_STENCIL_OP_KEEP, .zfail_f = NVN_STENCIL_OP_KEEP, .zpass_f = NVN_STENCIL_OP_REPLACE,
                           .fail_b = NVN_STENCIL_OP_KEEP, .zfail_b = NVN_STENCIL_OP_KEEP, .zpass_b = NVN_STENCIL_OP_REPLACE};
            S.st_vmask[0] = S.st_vmask[1] = 0x40;
            S.st_wmask[0] = S.st_wmask[1] = sv == 0 ? 0x40 : 0xff;
            S.st_ref[0] = S.st_ref[1] = 0x00;   // matches 0x2d & 0x40 == 0
            uint64_t s0 = g_udc_saved_bytes;
            struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code = {0};
            code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt = (p_set_rt){.n = 1, .depth = &depth}; code.rt.color[0] = &color;
            code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr = (p_bind_program){&program, 3};
            code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            mtl_exec((const uint8_t *)&code);
            rp_end();
            uint64_t saved = g_udc_saved_bytes - s0;
            id<MTLBuffer> sb = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:sb destinationOffset:0 destinationBytesPerRow:8 destinationBytesPerImage:64 options:MTLBlitOptionStencilFromDepthStencil];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "invariant stencil submission completes");
            uint8_t st0 = ((const uint8_t *)sb.contents)[0];
            if (sv == 0) {
                CHECK(saved == 320 && st0 == 0x2d, "SMAA EQUAL/REPLACE (wmask<=rmask) elides depth+stencil stores (320 B) and preserves stencil");
            } else {
                CHECK(saved == 256 && st0 == 0x00, "EQUAL/REPLACE with wmask outside rmask keeps stencil store (256 B depth saved) and writes ref");
            }
        }
        open_pass_checks(lib);

        // Mid-pass full OP_CLEAR_DS ends the pass in mtl_exec, so pass_unused_load_mask elides unused depth/stencil loads;
        // partial-stencil, partial-scissor, and conditional OP_CLEAR_DS must keep depth/stencil loads and preserve exact pixels.
        for (int cv = 0; cv < 4; cv++) {
            const float blue[] = {0, 0, 1, 1}, grey[] = {.3f, .4f, .5f, .6f};
            nv_begin(&nv_color, &nv_depth, PW); P(nvnCommandBufferClearColor)(&nv_cmd, 0, blue, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .75f, 1, 0x2d, 0xff);
            NVNcommandHandle h = nv_end(); nv_submit(1, &h); nv_finish();
            nv_begin(&other_color, &other_depth, OTHER); P(nvnCommandBufferClearColor)(&nv_cmd, 0, grey, 15); P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .2f, 1, 0x11, 0xff);
            nv_state(1, 1, 1, NVN_DEPTH_FUNC_LESS, 0); nv_draw(&nv_red); h = nv_end(); nv_submit(1, &h); nv_finish();

            nv_begin(&nv_color, &nv_depth, PW);
            nv_state(1, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 0); nv_draw(&nv_red);   // pass 1 does not use depth/stencil
            if (cv == 0) {
                // Full-scissor all-mask ClearDepthStencil -> ends pass 1, elides pass 1 depth/stencil load
                P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .25f, 1, 0x55, 0xff);
                nv_state(1, 1, 0, NVN_DEPTH_FUNC_GREATER, 1);
                P(nvnCommandBufferSetStencilRef)(&nv_cmd, NVN_FACE_FRONT_AND_BACK, 0x55);
                nv_draw(&nv_green);
            } else if (cv == 1) {
                // Partial stencil mask -> clear_ds_tri stays in pass 1, must keep stencil load so upper nibble 0x20 survives
                P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .25f, 0, 0x05, 0x0f);
                nv_state(1, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 1);
                P(nvnCommandBufferSetStencilRef)(&nv_cmd, NVN_FACE_FRONT_AND_BACK, 0x25);
                nv_draw(&nv_green);
            } else if (cv == 2) {
                // Partial scissor -> clear_ds_tri stays in pass 1, must keep depth load outside scissor
                P(nvnCommandBufferSetScissor)(&nv_cmd, 0, 0, PW / 2, PH);
                P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .25f, 1, 0x55, 0xff);
                P(nvnCommandBufferSetScissor)(&nv_cmd, 0, 0, PW, PH);
                nv_state(1, 1, 0, NVN_DEPTH_FUNC_LESS, 0);   // 0.5 < 0.75 (right half) passes, 0.5 < 0.25 (left half) fails
                nv_draw(&nv_green);
            } else {
                // Conditional rendering disabled -> ClearDepthStencil skipped, pass 1 stays open, later depth test reads 0.75
                P(nvnCommandBufferSetRenderEnable)(&nv_cmd, 0);
                P(nvnCommandBufferClearDepthStencil)(&nv_cmd, .25f, 1, 0x55, 0xff);
                P(nvnCommandBufferSetRenderEnable)(&nv_cmd, 1);
                nv_state(1, 1, 0, NVN_DEPTH_FUNC_LESS, 0);
                nv_draw(&nv_green);
            }
            h = nv_end();
            uint64_t p0 = g_stat_pass, l0 = g_bw_load;
            nv_submit(1, &h); nv_finish();
            uint64_t passes = g_stat_pass - p0, loaded = g_bw_load - l0;
            const NVNcopyRegion region = {0, 0, 0, PW, PH, 1};
            P(nvnCommandBufferBeginRecording)(&nv_cmd); P(nvnCommandBufferCopyTextureToBuffer)(&nv_cmd, &nv_color, NULL, &region, nv_out, 0); h = nv_end(); nv_submit(1, &h); nv_finish();
            static const uint8_t green[4] = {0, 255, 0, 255}, red[4] = {255, 0, 0, 255};
            int wrong = 0;
            for (int y = 0; y < PH; y++) for (int x = 0; x < PW; x++) {
                const uint8_t *want = (cv == 2 && x < PW / 2) ? red : green;
                wrong += !!memcmp(nv_memory + OUT_OFF + (y * PW + x) * 4, want, 4);
            }
            if (cv == 0) {
                CHECK(passes == 2 && loaded == 2 * PBYTES && wrong == 0, "mid-pass full OP_CLEAR_DS ends pass 1, elides pass 1 depth/stencil load, and clears for pass 2");
            } else if (cv == 1) {
                CHECK(loaded > PBYTES && wrong == 0, "mid-pass partial-stencil OP_CLEAR_DS keeps depth/stencil load and preserves unmasked stencil bits");
            } else if (cv == 2) {
                CHECK(loaded > PBYTES && wrong == 0, "mid-pass partial-scissor OP_CLEAR_DS keeps depth/stencil load outside scissor");
            } else {
                CHECK(passes == 1 && loaded > PBYTES && wrong == 0, "skipped conditional OP_CLEAR_DS keeps pass open and loads original depth");
            }
        }
        // Clear-only stencil pass on Depth32Float_Stencil8 (rp_begin_ex(1) / lc_land_group) elides depth load/store and preserves DRAM depth.
        {
            static uint64_t f_cs = 4000; mtl_set_frame(++f_cs);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            struct { op_hdr rt_h; p_set_rt rt; op_hdr cl_h; p_clear_ds cl; op_hdr end; } code = {0};
            code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt = (p_set_rt){.n = 0, .depth = &depth};
            code.cl_h = (op_hdr){OP_CLEAR_DS, sizeof(op_hdr) + sizeof(p_clear_ds)};
            code.cl = (p_clear_ds){.depth = 0.0f, .depth_mask = 0, .stencil = 0x5a, .stencil_mask = 0xff};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            uint64_t l0 = g_bw_load;
            mtl_exec((const uint8_t *)&code);
            rp_flush();
            uint64_t loaded = g_bw_load - l0;
            id<MTLBuffer> db = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            id<MTLBuffer> sb = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:db destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256 options:MTLBlitOptionDepthFromDepthStencil];
            [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:sb destinationOffset:0 destinationBytesPerRow:8 destinationBytesPerImage:64 options:MTLBlitOptionStencilFromDepthStencil];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "clear-only stencil pass submission completes");
            CHECK(loaded == 0, "clear-only stencil pass elides un-cleared depth load (0 bytes loaded)");
            CHECK(((const float *)db.contents)[0] == 0.75f && ((const uint8_t *)sb.contents)[0] == 0x5a,
                  "clear-only stencil pass writes stencil 0x5a while preserving untouched DRAM depth 0.75");
        }
        // dbnd_reads_depth: full-range [0, 1] bounds never read depth; nontrivial bounds read depth only when dbnd_hw() is supported.
        {
            p_depth_bounds off = {.on = 0, .lo = 0.2f, .hi = 0.8f};
            p_depth_bounds full = {.on = 1, .lo = 0.0f, .hi = 1.0f};
            p_depth_bounds sub = {.on = 1, .lo = 0.2f, .hi = 0.8f};
            CHECK(!dbnd_reads_depth(&off), "dbnd_reads_depth is 0 when depth bounds are disabled");
            CHECK(!dbnd_reads_depth(&full), "dbnd_reads_depth is 0 for full-range [0, 1] bounds");
            CHECK(dbnd_reads_depth(&sub) == (dbnd_on() && dbnd_hw()), "dbnd_reads_depth matches hardware depth-bounds support");
            // On a draw with dt=0, dw=0, st=0 and full-range [0, 1] depth bounds enabled, depth load is elided.
            static uint64_t f_db = 4100; mtl_set_frame(++f_db);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            S.ds = (ds_st){0}; S.dbnd = full;
            struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code = {0};
            code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt = (p_set_rt){.n = 1, .depth = &depth}; code.rt.color[0] = &color;
            code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr = (p_bind_program){&program, 3};
            code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            uint64_t l0 = g_bw_load;
            mtl_exec((const uint8_t *)&code);
            rp_end();
            uint64_t loaded = g_bw_load - l0;
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "full-range depth-bounds draw completes");
            CHECK(loaded == 256, "full-range [0, 1] depth bounds elides depth+stencil load when dt=0 dw=0 (only 256 B color loaded)");
        }
        // Binding a VS+FS program with ALL_GRAPHICS_BITS (0x1f) or Switch 2 graphics bits (0xdf) fills S.bst[2..4]
        // with the same prog_t even though it has no tess/geo/mesh stages: pass_unused_load_mask must inspect the
        // resolved NvProg stages and still elide untouched depth+stencil loads, while keeping loads when sh[2] exists.
        {
            const uint32_t stage_masks[2] = {0x1fu, 0xdfu};
            for (int mi = 0; mi < 2; mi++) {
                static uint64_t f_ag = 4200; mtl_set_frame(++f_ag);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
                S.ds = (ds_st){0};
                struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code = {0};
                code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
                code.rt = (p_set_rt){.n = 1, .depth = &depth}; code.rt.color[0] = &color;
                code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
                code.pr = (p_bind_program){&program, stage_masks[mi]};
                code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
                code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
                code.end = (op_hdr){OP_END, sizeof(op_hdr)};
                uint64_t l0 = g_bw_load;
                mtl_exec((const uint8_t *)&code);
                rp_end();
                uint64_t loaded = g_bw_load - l0;
                id<MTLBuffer> db = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
                [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:db destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256 options:MTLBlitOptionDepthFromDepthStencil];
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "ALL_GRAPHICS_BITS bind draw completes");
                CHECK(loaded == 256 && ((const float *)db.contents)[0] == 0.75f,
                      mi == 0 ? "ALL_GRAPHICS_BITS (0x1f) VS+FS bind elides untouched depth+stencil load and preserves DRAM depth"
                              : "Switch 2 graphics stage mask (0xdf) VS+FS bind elides untouched depth+stencil load and preserves DRAM depth");
            }
            // Verify pass_draw_used_mask_cached stays conservative when bst[2..4] actually carries a stage.
            pulm_pc_ent pc[16] = {{0}};
            NvProg *pr_geo = [NvProg new];
            NvProg *pr_base = serial_get(program.serial);
            pr_geo->sh[0] = pr_base->sh[0]; pr_geo->sh[1] = pr_base->sh[1];
            pr_geo->sh[2] = [NvShader new]; pr_geo->stages = (1u << 0) | (1u << 1) | (1u << 2);
            prog_t geo_prog = {.serial = 999888};
            serial_put(geo_prog.serial, pr_geo);
            const prog_t *bst_geo[5] = {&geo_prog, &geo_prog, &geo_prog, &geo_prog, &geo_prog};
            ds_st ds0 = {0}; chmask_st cm0 = {.mask = 0xffffffffu}; color_st col0 = {0}; p_depth_bounds dbnd0 = {0};
            uint32_t lm = (1u << 0) | (1u << 8) | (1u << 9);
            uint32_t used_geo = pass_draw_used_mask_cached(bst_geo, &cm0, &col0, &ds0, &dbnd0, 0, lm, pc);
            CHECK(used_geo == lm, "pass_draw_used_mask_cached stays conservative when bst[2] carries a geometry stage");
            serial_del(geo_prog.serial);
        }
    }
    printf("UNWRITTEN_STORE %d checks, %d failed\n",checks,failed); return failed!=0;
} }
