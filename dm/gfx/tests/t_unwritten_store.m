// Read back all three attachment planes after production replay, with lookahead disabled.
// Compare store elision against an interleaved store-all control and literal pixel values.
#include "../nvn/nvn_mtl.m"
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
static result run(int mode) {
    static uint64_t frame; uint64_t started=bp_now(); mtl_set_frame(++frame);
    state_reset(); memset(&R,0,sizeof R); mtl_sub_begin(); seed();
    S.ds=(ds_st){.dt=1,.dw=mode==1||mode==7||mode==MASKED_COLOR,.df=NVN_DEPTH_FUNC_LESS,.st=mode==2,
        .sf_f=NVN_STENCIL_FUNC_ALWAYS,.sf_b=NVN_STENCIL_FUNC_ALWAYS,
        .fail_f=NVN_STENCIL_OP_KEEP,.zfail_f=NVN_STENCIL_OP_KEEP,.zpass_f=NVN_STENCIL_OP_REPLACE,
        .fail_b=NVN_STENCIL_OP_KEEP,.zfail_b=NVN_STENCIL_OP_KEEP,.zpass_b=NVN_STENCIL_OP_REPLACE};
    S.st_ref[0]=S.st_ref[1]=0x36;
    S.st_vmask[0]=S.st_vmask[1]=S.st_wmask[0]=S.st_wmask[1]=255;
    if (mode==MASKED_COLOR || mode==REMAPPED_COLOR) S.chmask.mask&=~0xfu;
    struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code={0};
    code.rt_h=(op_hdr){OP_SET_RT,sizeof(op_hdr)+sizeof(p_set_rt)};
    code.rt=(p_set_rt){.n=1,.depth=&depth}; code.rt.color[0]=&color;
    code.pr_h=(op_hdr){OP_BIND_PROGRAM,sizeof(op_hdr)+sizeof(p_bind_program)};
    code.pr=(p_bind_program){mode==REMAPPED_COLOR?&remapped_program:mode==NO_COLOR_OUTPUT?&no_color_program:&program,3};
    code.draw_h=(op_hdr){OP_DRAW,sizeof(op_hdr)+sizeof(p_draw)};
    code.draw=(p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES,0,3}; code.end=(op_hdr){OP_END,sizeof(op_hdr)};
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
int main(int argc,char **argv) { @autoreleasepool {
    int bench=argc>1&&!strcmp(argv[1],"--bench"); if(bench) { width=1920; height=1080; repeats=32; }
    mtl_init();
    color.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D,.format=NVN_FORMAT_RGBA8,.width=width,.height=height,.depth=1,.levels=1,.samples=1};
    depth.d=color.d; depth.d.format=NVN_FORMAT_DEPTH32F_STENCIL8;
    NSError *error=nil;
    id<MTLLibrary> lib=[g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;vertex float4 v(uint n[[vertex_id]]){float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)};return float4(p[n],.5,1);}\nfragment float4 f(){return float4(1,0,0,1);} fragment void no_color(){}" options:nil error:&error];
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
        // Verify load elision (g_bw_load): bare OP_END has an uncertain pass boundary (nq_worker can coalesce another
        // list into g_enc), so unused loads are preserved; an explicit pass boundary still elides unused loads.
        uint64_t l0 = g_bw_load;
        result r_nc = run(NO_COLOR_OUTPUT);
        CHECK(g_bw_load - l0 == 576, "bare OP_END preserves attachment loads when pass boundary is uncertain");
        CHECK(r_nc.color[0] == 0 && r_nc.color[3] == 255 && r_nc.stencil[0] == 0x2d, "bare OP_END preserves DRAM color and stencil");

        // Explicit pass boundary (deferred unbind drained at OP_END): unused color and stencil loads are elided.
        {
            static uint64_t f_ub = 900; mtl_set_frame(++f_ub);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            S.ds = (ds_st){.dt = 1, .df = NVN_DEPTH_FUNC_LESS};
            struct {
                op_hdr rt_h; p_set_rt rt;
                op_hdr pr_h; p_bind_program pr;
                op_hdr draw_h; p_draw draw;
                op_hdr unb_h; p_set_rt unb;
                op_hdr end;
            } code = {0};
            code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt = (p_set_rt){.n = 1, .depth = &depth}; code.rt.color[0] = &color;
            code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr = (p_bind_program){&no_color_program, 3};
            code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.unb_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            uint64_t lb = g_bw_load;
            mtl_exec_rest(NULL, 0);
            mtl_exec((const uint8_t *)&code);
            rp_end();
            uint64_t loaded = g_bw_load - lb;
            id<MTLBuffer> rb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            id<MTLBuffer> sb = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:tex_mtl(&color) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
            [blit() copyFromTexture:tex_mtl(&depth) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:sb destinationOffset:0 destinationBytesPerRow:8 destinationBytesPerImage:64 options:MTLBlitOptionStencilFromDepthStencil];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "explicit-unbind load elision submission completes");
            const uint8_t *px = rb.contents, *st = sb.contents;
            CHECK(loaded == 256, "unused color and stencil attachments skip DRAM tile loads when unbind closes pass");
            CHECK(px[0] == 0 && px[3] == 255 && st[0] == 0x2d, "unused DontCare load+store preserves DRAM color and stencil");
        }

        // Coalesced second command list and zero-sized mid-pass dispatch: an 8x8 green image receiving a no-color draw
        // followed by a half-width red draw in the same open render pass must preserve all 32 untouched green pixels.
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
                mtl_sub_coalesce_step();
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
            CHECK(g_stat_pass == p0 + 1, scenario == 0 ? "coalesced lists stay in one render pass" : "zero-sized dispatch stays in one render pass");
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
        for (int variant = 0; variant < 4; variant++) {
            static uint64_t f2 = 1000; mtl_set_frame(++f2);
            state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed();
            S.ds = (ds_st){0};
            if (variant == 1) S.color.blend_en = 1;            // blended -> must load
            if (variant == 2) { R.has_sc = 1; R.sc = (p_scissor){0, 0, 4, 8}; } // partial scissor -> must load
            if (variant == 3) { S.poly.cull = NVN_FACE_FRONT; S.poly.front = NVN_FRONT_FACE_CCW; } // culled -> must load
            struct { op_hdr rt_h; p_set_rt rt; op_hdr pr_h; p_bind_program pr; op_hdr draw_h; p_draw draw; op_hdr end; } code = {0};
            code.rt_h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
            code.rt = (p_set_rt){.n = 1}; code.rt.color[0] = &color;
            code.pr_h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
            code.pr = (p_bind_program){&fs_prog, 3};
            code.draw_h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
            code.draw = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3, 1, 0, 0};
            code.end = (op_hdr){OP_END, sizeof(op_hdr)};
            uint64_t lb = g_bw_load;
            mtl_exec((const uint8_t *)&code);
            rp_end();
            uint64_t loaded = g_bw_load - lb;
            id<MTLBuffer> rb = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
            [blit() copyFromTexture:tex_mtl(&color) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "fullscreen-tri load elision submission completes");
            const uint8_t *px = rb.contents;
            if (variant == 0) {
                CHECK(loaded == 0, "opaque fullscreen-triangle first draw elides color attachment load");
                int all_red = 1; for (int i = 0; i < 64; i++) all_red &= (px[4*i]==255 && px[4*i+1]==0 && px[4*i+2]==0 && px[4*i+3]==255);
                CHECK(all_red, "opaque fullscreen-triangle first draw writes all 64 pixels");
            } else {
                CHECK(loaded == 256, "blended, scissored, or culled fullscreen-triangle draw keeps color load");
            }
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
            for (int variant = 0; variant < 4; variant++) {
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
                    .prim = variant == 3 ? NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP : NVN_DRAW_PRIMITIVE_TRIANGLES,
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
                if (variant == 0 || variant == 3) {
                    CHECK(loaded == 0, "opaque indexed pos_expr fullscreen draw elides color attachment load");
                    int all_red = 1; for (int i = 0; i < 64; i++) all_red &= (px[4*i]==255 && px[4*i+1]==0 && px[4*i+2]==0 && px[4*i+3]==255);
                    CHECK(all_red, "opaque indexed pos_expr fullscreen draw writes all 64 pixels");
                } else {
                    CHECK(loaded == 256, "partial-UBO or GPU-written-UBO pos_expr draw keeps color load");
                }
            }
        }
    }
    printf("UNWRITTEN_STORE %d checks, %d failed\n",checks,failed); return failed!=0;
} }
