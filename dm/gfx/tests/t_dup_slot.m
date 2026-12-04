// Duplicate colour render-target slots (same texture, level, and layer bound to more than one slot):
// each duplicate group attaches only its actively written sibling per pass (splitting the pass on an owner switch),
// transfers pending colour clears on an omitted sibling to its attached owner, preserves dead-duplicate passes (BotW)
// in one pass, and still flags genuine simultaneous writes to two aliased slots with RED_ONCE(79).
// make -C dm/gfx/tests GAME=010051F0207B2000 check_t_dup_slot
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL line %d: %s\n", __LINE__, label); } } while (0)

enum { W = 4 };

static uint32_t read_pixel(id<MTLCommandQueue> queue, id<MTLTexture> tex) {
    id<MTLBuffer> buf = [g_dev newBufferWithLength:W * W * 4 options:MTLResourceStorageModeShared];
    if (!buf) abort();
    id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:tex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, W, 1)
              toBuffer:buf destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * W * 4];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "readback command buffer completes");
    return ((const uint32_t *)buf.contents)[0];
}

int main(void) { @autoreleasepool {
    mtl_init();
    id<MTLCommandQueue> queue = [g_dev newCommandQueue];
    static NSString *const src = @"\
#include <metal_stdlib>\n\
using namespace metal;\n\
vertex float4 vmain(uint vid [[vertex_id]]) {\n\
    float2 p = float2((vid == 1u) ? 3.0f : -1.0f, (vid == 2u) ? 3.0f : -1.0f);\n\
    return float4(p, 0.0f, 1.0f);\n\
}\n\
struct FOut { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; };\n\
fragment FOut fmain() {\n\
    FOut o;\n\
    o.c0 = float4(1.0f, 0.5f, 0.25f, 0.75f);\n\
    o.c1 = float4(1.0f, 0.25f, 0.5f, 1.0f);\n\
    return o;\n\
}\n";
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
    CHECK(lib != nil, "synthetic shader library compiles");
    if (!lib) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return 1; }

    NvProg *pr = [NvProg new];
    pr->sh[0] = [NvShader new]; pr->sh[0]->fn = [lib newFunctionWithName:@"vmain"]; pr->sh[0]->stage = 0;
    snprintf(pr->sh[0]->key, sizeof pr->sh[0]->key, "vdup_b");
    pr->sh[1] = [NvShader new]; pr->sh[1]->fn = [lib newFunctionWithName:@"fmain"]; pr->sh[1]->stage = 1;
    pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 0x3;
    snprintf(pr->sh[1]->key, sizeof pr->sh[1]->key, "fdup_b");

    static prog_t prog_obj = {.magic = MAGIC('P','R','O','G'), .serial = 99601};
    serial_put(prog_obj.serial, pr);

    static tex_t target = {.magic = MAGIC('T','E','X',0), .serial = 99602};
    target.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = W, .height = W, .depth = 1, .levels = 1, .samples = 1};
    id<MTLTexture> mtl_tex = [g_dev newTextureWithDescriptor:tex_desc(&target, 0)];
    CHECK(mtl_tex != nil, "target texture allocates");
    if (!mtl_tex) return 1;
    res_add(mtl_tex); mtl_tex_init(&target); serial_put(target.serial, mtl_tex);

    uint8_t *cmds = NULL;
    if (posix_memalign((void **)&cmds, (size_t)getpagesize(), 65536)) abort();
    mtl_pool_add(cmds, 65536);

    #define CMD_BEGIN() size_t used = 0; memset(cmds, 0, 65536)
    #define EMIT(OP, X) do { size_t z = (8 + sizeof(X) + 7) & ~7ull; op_hdr h = {OP, (uint32_t)z}; memcpy(cmds + used, &h, 8); memcpy(cmds + used + 8, &(X), sizeof(X)); used += z; } while (0)
    #define CMD_END() do { op_hdr e = {OP_END, 8}; memcpy(cmds + used, &e, 8); } while (0)
    #define SET_WM(M) do { p_bind_state bs = {.kind = 2}; chmask_st cm = {.mask = (uint32_t)(M)}; memcpy(bs.bytes, &cm, sizeof cm); EMIT(OP_BIND_STATE, bs); } while (0)

    p_set_rt rt_dup = {.n = 2}; rt_dup.color[0] = &target; rt_dup.color[1] = &target;
    p_set_rt rt_one = {.n = 1}; rt_one.color[0] = &target;
    p_viewports vp = {.n = 1}; vp.v[0][2] = W; vp.v[0][3] = W;
    p_scissor sc = {0, 0, W, W};
    p_bind_program bp = {&prog_obj, 3};
    p_draw dr = {.prim = 4, .count = 3, .instances = 1};

    // Case 1: c0 = c1 = target, clear in earlier pass to (0x40, 0x80, 0xbf, 0x00), then draw only slot 1 alpha (wm=0x80).
    {
        g_red_once[79] = 0;
        CMD_BEGIN();
        EMIT(OP_SET_RT, rt_one); EMIT(OP_VIEWPORTS, vp); EMIT(OP_SCISSOR, sc);
        p_clear_color cl = {.index = 0, .mask = 0xf, .rgba = {64.f / 255.f, 128.f / 255.f, 191.f / 255.f, 0.f}};
        EMIT(OP_CLEAR_COLOR, cl);
        EMIT(OP_SET_RT, rt_dup); EMIT(OP_BIND_PROGRAM, bp); SET_WM(0x80); EMIT(OP_DRAW, dr);
        CMD_END();
        state_reset(); memset(&R, 0, sizeof R);
        mtl_sub_begin(); mtl_exec(cmds);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "case 1 commits");
        CHECK(!mtl_last_commit_error(), "case 1 has no GPU error");
        uint32_t px = read_pixel(queue, mtl_tex);
        CHECK(px == 0xffbf8040u, "case 1: slot-1 alpha write lands while preserving RGB");
        CHECK(g_red_once[79] == 0, "case 1: no RED_ONCE(79) on slot-1-only write");
    }

    // Case 2: c0 = c1 = target, pending ClearColor(slot 0) to green, immediately followed by slot-1 red write (wm=0x10).
    {
        g_red_once[79] = 0;
        CMD_BEGIN();
        EMIT(OP_SET_RT, rt_dup); EMIT(OP_VIEWPORTS, vp); EMIT(OP_SCISSOR, sc);
        p_clear_color cl = {.index = 0, .mask = 0xf, .rgba = {0.f, 1.f, 0.f, 0.f}};
        EMIT(OP_CLEAR_COLOR, cl);
        EMIT(OP_BIND_PROGRAM, bp); SET_WM(0x10); EMIT(OP_DRAW, dr);
        CMD_END();
        state_reset(); memset(&R, 0, sizeof R);
        mtl_sub_begin(); mtl_exec(cmds);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "case 2 commits");
        CHECK(!mtl_last_commit_error(), "case 2 has no GPU error");
        uint32_t px = read_pixel(queue, mtl_tex);
        CHECK(px == 0x0000ffffu, "case 2: slot-0 clear transfers to slot 1 and slot-1 red write lands");
        CHECK(g_red_once[79] == 0, "case 2: no RED_ONCE(79) when clear transfers to slot 1");
    }

    // Case 3: mid-pass switch under one SetRenderTargets: draw 1 writes slot 1 alpha (wm=0x80), draw 2 writes slot 0 RGB (wm=0x07).
    {
        g_red_once[79] = 0;
        CMD_BEGIN();
        EMIT(OP_SET_RT, rt_dup); EMIT(OP_VIEWPORTS, vp); EMIT(OP_SCISSOR, sc);
        p_clear_color cl = {.index = 0, .mask = 0xf, .rgba = {0.f, 0.f, 0.f, 0.f}};
        EMIT(OP_CLEAR_COLOR, cl);
        EMIT(OP_BIND_PROGRAM, bp);
        SET_WM(0x80); EMIT(OP_DRAW, dr);
        SET_WM(0x07); EMIT(OP_DRAW, dr);
        CMD_END();
        state_reset(); memset(&R, 0, sizeof R);
        uint64_t p0 = g_stat_pass;
        mtl_sub_begin(); mtl_exec(cmds);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "case 3 commits");
        CHECK(!mtl_last_commit_error(), "case 3 has no GPU error");
        uint32_t px = read_pixel(queue, mtl_tex);
        CHECK(px == 0xff4080ffu, "case 3: mid-pass switch from slot 1 to slot 0 preserves both alpha and RGB");
        CHECK(g_stat_pass - p0 == 2, "case 3: owner switch splits cleanly into 2 passes");
        CHECK(g_red_once[79] == 0, "case 3: no RED_ONCE(79) on sequential slot switch");
    }

    // Case 4: dead duplicate (BotW pattern: c0 = c1, wm=0x0f only writes slot 0) stays in 1 pass.
    {
        g_red_once[79] = 0;
        CMD_BEGIN();
        EMIT(OP_SET_RT, rt_dup); EMIT(OP_VIEWPORTS, vp); EMIT(OP_SCISSOR, sc);
        p_clear_color cl = {.index = 0, .mask = 0xf, .rgba = {0.f, 0.f, 0.f, 0.f}};
        EMIT(OP_CLEAR_COLOR, cl);
        EMIT(OP_BIND_PROGRAM, bp); SET_WM(0x0f); EMIT(OP_DRAW, dr);
        CMD_END();
        state_reset(); memset(&R, 0, sizeof R);
        uint64_t p0 = g_stat_pass;
        mtl_sub_begin(); mtl_exec(cmds);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "case 4 commits");
        CHECK(!mtl_last_commit_error(), "case 4 has no GPU error");
        uint32_t px = read_pixel(queue, mtl_tex);
        CHECK(px == 0xbf4080ffu, "case 4: dead duplicate writes slot 0 RGBA cleanly");
        CHECK(g_stat_pass - p0 == 1, "case 4: dead duplicate uses 1 pass with no split");
        CHECK(g_red_once[79] == 0, "case 4: no RED_ONCE(79) on dead duplicate");
    }

    // Case 5: simultaneous write to both slot 0 and slot 1 in one draw (wm=0x87) keeps slot 0 safe and reports RED_ONCE(79).
    {
        g_red_once[79] = 0;
        CMD_BEGIN();
        EMIT(OP_SET_RT, rt_dup); EMIT(OP_VIEWPORTS, vp); EMIT(OP_SCISSOR, sc);
        p_clear_color cl = {.index = 0, .mask = 0xf, .rgba = {0.f, 0.f, 0.f, 0.f}};
        EMIT(OP_CLEAR_COLOR, cl);
        EMIT(OP_BIND_PROGRAM, bp); SET_WM(0x87); EMIT(OP_DRAW, dr);
        CMD_END();
        state_reset(); memset(&R, 0, sizeof R);
        mtl_sub_begin(); mtl_exec(cmds);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "case 5 commits");
        CHECK(!mtl_last_commit_error(), "case 5 has no GPU error");
        uint32_t px = read_pixel(queue, mtl_tex);
        CHECK(px == 0x004080ffu, "case 5: simultaneous write keeps slot 0 RGB without TBDR clobber");
        CHECK(g_red_once[79] > 0, "case 5: simultaneous write still reports RED_ONCE(79)");
    }

    mtl_pool_del(cmds); mtl_drain(); free(cmds);
    mtl_tex_release(&target);
    printf("t_dup_slot: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
