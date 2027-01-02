// Default performance paths: real replay and Metal pixels, plus a gated CPU
// completion owner. No game shaders/files or frame timing is used as an oracle.
#import <Foundation/Foundation.h>
#include <pthread.h>
#include <time.h>
#include <errno.h>

// Redirect only this translation unit, and only while the CPU budget cases run.
static int test_budget_active;
static void (*test_event_completion)(void);
static void (*test_cond_completion)(void);
static struct {
    uint64_t now, event_elapsed, event_ms, event_fence;
    int event_calls, event_success, cond_calls;
    int64_t cond_remaining, cond_first;   // the last and the first condition wait's deadline, from the virtual now
} test_budget;
static uint64_t test_clock_gettime_nsec_np(clockid_t clock) {
    return test_budget_active ? test_budget.now : clock_gettime_nsec_np(clock);
}
static int test_clock_gettime(clockid_t clock, struct timespec *t) {
    if (!test_budget_active) return clock_gettime(clock, t);
    uint64_t ns = test_budget.now + (clock == CLOCK_REALTIME ? 1000000000000ull : 0);
    *t = (struct timespec){.tv_sec = ns / 1000000000ull, .tv_nsec = ns % 1000000000ull};
    return 0;
}
static int test_pthread_cond_timedwait(pthread_cond_t *cond, pthread_mutex_t *mutex, const struct timespec *deadline) {
    if (!test_budget_active) return pthread_cond_timedwait(cond, mutex, deadline);
    test_budget.cond_calls++;
    test_budget.cond_remaining = (int64_t)deadline->tv_sec * 1000000000ll + deadline->tv_nsec
        - (int64_t)(test_budget.now + 1000000000000ull);
    if (test_budget.cond_calls == 1) test_budget.cond_first = test_budget.cond_remaining;
    if (test_cond_completion) { test_cond_completion(); return 0; }
    return ETIMEDOUT;
}
@interface WaitBudgetEvent : NSObject { uint64_t _signaledValue; }
@property (nonatomic) uint64_t signaledValue;
- (BOOL)waitUntilSignaledValue:(uint64_t)value timeoutMS:(uint64_t)milliseconds;
@end
@implementation WaitBudgetEvent
- (uint64_t)signaledValue { return _signaledValue; }
- (void)setSignaledValue:(uint64_t)value { if (value > _signaledValue) _signaledValue = value; }
- (BOOL)waitUntilSignaledValue:(uint64_t)value timeoutMS:(uint64_t)milliseconds {
    test_budget.event_calls++;
    test_budget.event_fence = value;
    test_budget.event_ms = milliseconds;
    if (test_event_completion) {
        test_event_completion();
        if (_signaledValue >= value) return YES;
    }
    test_budget.now += test_budget.event_elapsed;
    return test_budget.event_success || _signaledValue >= value;
}
@end
#define clock_gettime_nsec_np test_clock_gettime_nsec_np
#define clock_gettime test_clock_gettime
#define pthread_cond_timedwait test_pthread_cond_timedwait
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#undef pthread_cond_timedwait
#undef clock_gettime
#undef clock_gettime_nsec_np
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(s,c) do { int ok=!!(c); checks++; failed+=!ok; printf("%s: %s\n",s,ok?"PASS":"FAIL"); } while(0)
typedef struct { uint8_t p[65536]; size_t n; } chain;
static void emit(chain *c, unsigned op, const void *a, size_t n) {
    size_t sz=(8+n+7)&~7ull; if(c->n+sz>sizeof c->p) abort();
    op_hdr h={op,(uint32_t)sz}; memcpy(c->p+c->n,&h,8);
    if(n) memcpy(c->p+c->n+8,a,n); c->n+=sz;
}
static tex_t texture(int target, int format, int layers) {
    static uint64_t serial=800000;
    serial++;
    tex_t t={.magic=MAGIC('T','E','X',0),.serial=serial,.off=(int64_t)serial<<20};
    t.d=(nvn_texdesc){.target=target,.format=format,.width=8,.height=8,.depth=layers,.levels=1,.samples=1};
    nvn_tex_layout(&t.d,&t.L); return t;
}
static void rt(chain *c, const tex_t *t, int layer, const tex_t *ds) {
    p_set_rt r={.n=1,.depth=ds}; r.color[0]=t;
    if(layer>=0) { r.has_cview[0]=1; r.cview[0]=(view_t){.set_layers=1,.min_layer=layer,.nlayers=1}; }
    emit(c,OP_SET_RT,&r,sizeof r);
}
static void bind(chain *c, const prog_t *p, int stages) {
    p_bind_program b={p,stages}; emit(c,OP_BIND_PROGRAM,&b,sizeof b);
}
static void triangle(chain *c) {
    p_draw d={.prim=NVN_DRAW_PRIMITIVE_TRIANGLES,.count=3,.instances=1}; emit(c,OP_DRAW,&d,sizeof d);
}
static void reset(void) {
    state_reset(); memset(&R,0,sizeof R); g_csh_n=0;
}
static uint64_t execute(chain *c) {
    emit(c,OP_END,NULL,0); reset(); mtl_sub_begin(); mtl_exec(c->p);
    uint64_t f=mtl_sub_commit(); CHECK("submission completes",mtl_wait(f,2000000000ull));
    mtl_drain(); CHECK("no GPU error",!mtl_last_commit_error()); return f;
}
static NvProg *make_program(id<MTLLibrary> lib, prog_t *pg, const char *fragment) {
    static uint64_t serial=900000; pg->serial=++serial;
    NvProg *p=[NvProg new]; p->sh[0]=[NvShader new]; p->sh[1]=[NvShader new];
    p->sh[0]->fn=[lib newFunctionWithName:@"v"]; p->sh[0]->stage=0;
    p->sh[1]->fn=[lib newFunctionWithName:@(fragment)]; p->sh[1]->stage=1;
    p->sh[1]->rf.color_known=1; p->sh[1]->rf.color_mask=1;
    serial_put(pg->serial,p); return p;
}
static void slices(id<MTLLibrary> lib) {
    tex_t t=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    prog_t pg={0}; NvProg *p=make_program(lib,&pg,"red");
    chain c={0}; bind(&c,&pg,3);
    // Between some layers the compact uniform and vertex buffer binds the recorder writes (OP_BIND_UBO_SMALL, OP_BIND_VBUF1; Mario Kart World binds them between its per-layer
    // draws): plain state, which must not end the look-ahead (sm_scan) any more than OP_BIND_UBO or OP_BIND_VBUF do
    for(int sl=0;sl<6;sl++) { rt(&c,&t,sl,NULL); triangle(&c);
        if(sl&1) { p_bind_ubo_small u={1,9,0,0}; emit(&c,OP_BIND_UBO_SMALL,&u,sizeof u); p_bind_vbuf1 v={15,0,0}; emit(&c,OP_BIND_VBUF1,&v,sizeof v); } }
    // Warm the demanded amplified pipeline before checking the actual merge.
    execute(&c);
    for(int i=0;i<g_sm_amp_n;i++) {
        for(int k=0;k<2000;k++) { os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock); if(done) break; usleep(1000); }
    }
    c.n-=8; uint64_t before=g_sm_ncont; execute(&c);
    CHECK("six independent slices take five continuations",!sm_on() || g_sm_ncont-before==5);
    id<MTLTexture> mt=tex_mtl(&t);
    id<MTLBuffer> out=[g_dev newBufferWithLength:6*256 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb=[g_q commandBuffer]; id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    for(int sl=0;sl<6;sl++) [e copyFromTexture:mt sourceSlice:sl sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:out destinationOffset:sl*256 destinationBytesPerRow:32 destinationBytesPerImage:256];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    int bad=0; const uint8_t *bytes=out.contents;
    for(int i=0;i<6*64;i++) bad+=memcmp(bytes+4*i,(uint8_t[]){255,0,0,255},4)!=0;
    CHECK("every pixel of all six layers is red",!bad);

    reset(); R.has_rt=1; R.rt.n=1; R.rt.color[0]=&t;
    R.rt.has_cview[0]=1; R.rt.cview[0]=(view_t){.set_layers=1,.nlayers=1};
    mtl_reg_tex(501,&t,NULL); S.tex[1][0]=501;
    p->sh[1]->rf.nb=1; p->sh[1]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_TEX,.reg=0};
    chain next={0}; rt(&next,&t,1,NULL); triangle(&next); emit(&next,OP_END,NULL,0); g_exec_next=next.p;
    sm_plan(p); CHECK("first draw sampling attachment cannot start slice merge",!g_sm_plan.on);
    int kinds[]={NVN_RB_TEXU,NVN_RB_TEXD,NVN_RB_TEXA};
    for(unsigned i=0;i<sizeof kinds/sizeof *kinds;i++) {
        p->sh[1]->rf.b[0].kind=kinds[i];
        CHECK("unknown/bindless attachment reads split merged pass",draw_samples_rt(p));
    }
    p->sh[1]->rf.nb=0; p->sh[1]->rf.bindless=1;
    CHECK("bindless reflection splits merged pass",draw_samples_rt(p));
    p->sh[1]->rf.bindless=0; p->sh[1]->rf.dyn=1;
    CHECK("dynamic reflection splits merged pass",draw_samples_rt(p));
    g_exec_next=NULL; g_sm_plan.on=0;
}
static tex_t texture_lv(int target, int format, int layers, int levels);
static void layers_zero(const tex_t *t, int levels, int layers);
static void wait_sm_amp(void) {
    for(int i=0;i<g_sm_amp_n;i++) for(int k=0;k<2000;k++) {
        os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock);
        if(done) break;
        usleep(1000);
    }
}
static int check_solid_2d_layers(const tex_t *t, int level, int lo, int hi, const uint8_t want[4]) {
    id<MTLTexture> mt=tex_mtl(t); NSUInteger w=MAX(t->d.width>>level,1u), h=MAX(t->d.height>>level,1u), img=w*h*4;
    int n=hi-lo+1; id<MTLBuffer> out=[g_dev newBufferWithLength:(NSUInteger)n*img options:MTLResourceStorageModeShared]; if(!out) return 1;
    id<MTLCommandBuffer> cb=[g_q commandBuffer]; id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    for(int s=0;s<n;s++) [e copyFromTexture:mt sourceSlice:(NSUInteger)(lo+s) sourceLevel:(NSUInteger)level sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(w,h,1) toBuffer:out destinationOffset:(NSUInteger)s*img destinationBytesPerRow:w*4 destinationBytesPerImage:img];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *bytes=out.contents;
    for(NSUInteger i=0;i<(NSUInteger)n*w*h;i++) if(memcmp(bytes+4*i,want,4)) return 1;
    return 0;
}
// A filter changes layers after each draw, overwriting the same fragment constants for the next face.
static void slice_copies(id<MTLLibrary> lib) {
    tex_t target=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    prog_t program={0}; NvProg *shader=make_program(lib,&program,"layer_color");
    NvShader *fragment=shader->sh[1];
    fragment->ae=[fragment->fn newArgumentEncoderWithBufferIndex:0]; fragment->arg_len=fragment->ae.encodedLength;
    fragment->rf.nb=1; fragment->rf.b[0]=(nvn_rbind){.kind=NVN_RB_CBUF,.reg=0,.aid=0,.fixw=36};
    uint8_t *memory=NULL; size_t size=64u<<10;
    if(posix_memalign((void **)&memory,getpagesize(),size)) abort();
    memset(memory,0,size); mtl_pool_add(memory,size);
    uint64_t uniform=(uintptr_t)memory+4096;
    enum { INDEPENDENT, UNRELATED_SPARSE, INDIRECT_BARRIER, GPU_SOURCE, ATTACHMENT_DEST };
    for(int mode=INDEPENDENT;mode<=ATTACHMENT_DEST;mode++) {
        uint64_t saved_vp_gen=0;
        if(mode==UNRELATED_SPARSE || mode==ATTACHMENT_DEST) {
            target=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
            target.mem=memory+16384;
        }
        if(mode==UNRELATED_SPARSE) saved_vp_gen=atomic_exchange(&g_vp_gen,1);
        chain commands={0};
        for(int layer=0;layer<6;layer++) {
            uint8_t *color=memory+layer*512;
            memset(color,32+layer*16,144);
            rt(&commands,&target,layer,NULL);
            uint64_t source=(uintptr_t)color;
            if(mode==ATTACHMENT_DEST)
                emit(&commands,OP_COPY_B2B,(uint64_t[]){source,(uintptr_t)target.mem+64,144},24);
            if(mode==GPU_SOURCE) {
                uint64_t staging=(uintptr_t)memory+8192;
                emit(&commands,OP_COPY_B2B,(uint64_t[]){source,staging,144},24);
                source=staging;
            }
            emit(&commands,OP_COPY_B2B,(uint64_t[]){source,uniform,144},24);
            bind(&commands,&program,3);
            emit(&commands,OP_RAST_DISCARD,&(p_rast_discard){0},sizeof(p_rast_discard));
            p_bind_ubo_small binding={1,0,144,uniform};
            emit(&commands,OP_BIND_UBO_SMALL,&binding,sizeof binding); triangle(&commands);
            uint32_t order=mode==INDIRECT_BARRIER?NVN_BARRIER_ORDER_INDIRECT_DATA_BIT:NVN_BARRIER_ORDER_PRIMITIVES_BIT;
            emit(&commands,OP_BARRIER,&order,sizeof order);
            emit(&commands,OP_BARRIER,&(uint32_t){NVN_BARRIER_INVALIDATE_TEXTURE_BIT},4);
        }
        if(mode==INDEPENDENT) { execute(&commands); wait_sm_amp(); commands.n-=8; }
        layers_zero(&target,1,6);
        uint64_t passes=g_stat_pass; execute(&commands);
        if(mode==UNRELATED_SPARSE) atomic_store(&g_vp_gen,saved_vp_gen);
        int merge=(mode==INDEPENDENT || mode==UNRELATED_SPARSE) && sm_on() && ubd_on() && barrier_game() && barrier_prim_on();
        CHECK(merge?"independent uniform copies keep six layers in one pass":"barrier policy or copy hazards keep separate passes",
              g_stat_pass-passes==(uint64_t)(merge?1:6));
        int bad=0;
        for(int layer=0;layer<6;layer++) bad|=check_solid_2d_layers(&target,0,layer,layer,memory+layer*512);
        CHECK("each layer uses its own copied constants",!bad);
        CHECK("the last copy reaches guest memory",!memcmp((void *)uniform,memory+5*512,144));
    }
    mtl_pool_del(memory); free(memory);
}
static int check_solid_3d_planes(const tex_t *t, int level, int lo, int hi, const uint8_t want[4]) {
    id<MTLTexture> mt=tex_mtl(t); NSUInteger w=MAX(t->d.width>>level,1u), h=MAX(t->d.height>>level,1u), img=w*h*4;
    int n=hi-lo+1; id<MTLBuffer> out=[g_dev newBufferWithLength:(NSUInteger)n*img options:MTLResourceStorageModeShared]; if(!out) return 1;
    id<MTLCommandBuffer> cb=[g_q commandBuffer]; id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    for(int z=0;z<n;z++) [e copyFromTexture:mt sourceSlice:0 sourceLevel:(NSUInteger)level sourceOrigin:MTLOriginMake(0,0,(NSUInteger)lo+z) sourceSize:MTLSizeMake(w,h,1) toBuffer:out destinationOffset:(NSUInteger)z*img destinationBytesPerRow:w*4 destinationBytesPerImage:img];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *bytes=out.contents;
    for(NSUInteger i=0;i<(NSUInteger)n*w*h;i++) if(memcmp(bytes+4*i,want,4)) return 1;
    return 0;
}
static void zero_3d(const tex_t *t, int depth) {
    id<MTLTexture> mt=tex_mtl(t); id<MTLCommandBuffer> cb=[g_q commandBuffer];
    for(int z=0;z<depth;z++) { MTLRenderPassDescriptor *d=[MTLRenderPassDescriptor renderPassDescriptor];
        d.colorAttachments[0].texture=mt; d.colorAttachments[0].depthPlane=(NSUInteger)z;
        d.colorAttachments[0].loadAction=MTLLoadActionClear; d.colorAttachments[0].clearColor=MTLClearColorMake(0,0,0,0); d.colorAttachments[0].storeAction=MTLStoreActionStore;
        [[cb renderCommandEncoderWithDescriptor:d] endEncoding]; }
    [cb commit]; [cb waitUntilCompleted];
}
static void slices_mrt(id<MTLLibrary> lib) {
    const uint8_t red[4]={255,0,0,255}, green[4]={0,255,0,255}, zero[4]={0,0,0,0};
    prog_t pg={0}; NvProg *p=make_program(lib,&pg,"two"); p->sh[1]->rf.color_mask=3;
    // Two 2D-array targets across six layers.
    tex_t a=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6), b=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    chain c={0}; bind(&c,&pg,3);
    for(int sl=0;sl<6;sl++) {
        p_set_rt r={.n=2}; r.color[0]=&a; r.color[1]=&b;
        for(int k=0;k<2;k++) { r.has_cview[k]=1; r.cview[k]=(view_t){.set_layers=1,.min_layer=(uint16_t)sl,.nlayers=1}; }
        emit(&c,OP_SET_RT,&r,sizeof r); triangle(&c);
    }
    execute(&c); wait_sm_amp();
    layers_zero(&a,1,6); layers_zero(&b,1,6);
    c.n-=8; uint64_t before=g_sm_ncont; execute(&c);
    int want_mrt=sm_on() && sm_mrt_on();
    CHECK("two 2D-array targets merge across six layers",g_sm_ncont-before==(uint64_t)(want_mrt?5:0));
    CHECK("both 2D-array targets hold their own colour in all six layers",!check_solid_2d_layers(&a,0,0,5,red) && !check_solid_2d_layers(&b,0,0,5,green));

    // Two 3D targets across depth planes 2..5 (nonzero lo exercises depthPlane offset + renderTargetArrayLength).
    tex_t d0=texture(NVN_TEXTURE_TARGET_3D,NVN_FORMAT_RGBA8,6), d1=texture(NVN_TEXTURE_TARGET_3D,NVN_FORMAT_RGBA8,6);
    chain c3={0}; bind(&c3,&pg,3);
    for(int z=2;z<6;z++) {
        p_set_rt r={.n=2}; r.color[0]=&d0; r.color[1]=&d1;
        for(int k=0;k<2;k++) { r.has_cview[k]=1; r.cview[k]=(view_t){.set_layers=1,.set_target=1,.min_layer=(uint16_t)z,.nlayers=1,.target=NVN_TEXTURE_TARGET_3D}; }
        emit(&c3,OP_SET_RT,&r,sizeof r); triangle(&c3);
    }
    execute(&c3); wait_sm_amp();
    zero_3d(&d0,6); zero_3d(&d1,6);
    c3.n-=8; before=g_sm_ncont; execute(&c3);
    CHECK("two 3D targets merge across depth planes 2..5",g_sm_ncont-before==(uint64_t)(want_mrt?3:0));
    CHECK("3D planes 2..5 hold their colours and planes 0..1 stay untouched",
        !check_solid_3d_planes(&d0,0,2,5,red) && !check_solid_3d_planes(&d1,0,2,5,green)
        && !check_solid_3d_planes(&d0,0,0,1,zero) && !check_solid_3d_planes(&d1,0,0,1,zero));

    // Duplicate/aliasing MRT targets must refuse slice merge.
    void *mem=NULL; if(posix_memalign(&mem,getpagesize(),getpagesize())) abort();
    tex_t alias0=a, alias1=b; alias0.mem=mem; alias1.mem=(uint8_t *)mem+64; alias0.L.size=256; alias1.L.size=256;
    p_set_rt ra={.n=2}; ra.color[0]=&alias0; ra.color[1]=&alias1;
    ra.has_cview[0]=ra.has_cview[1]=1;
    ra.cview[0]=ra.cview[1]=(view_t){.set_layers=1,.min_layer=0,.nlayers=1};
    p_set_rt rb=ra; rb.cview[0].min_layer=rb.cview[1].min_layer=1;
    int sl=-1;
    CHECK("storage-aliasing MRT targets refuse slice merge",!sm_rt_slice(&ra,&rb,&sl));
    free(mem);

    // Mip-level extent comparison: 16x16 level 1 matches 8x8 level 0, whereas 16x16 level 0 mismatches 8x8 level 0.
    tex_t big=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    big.d.width=16; big.d.height=16; big.d.levels=2; nvn_tex_layout(&big.d,&big.L);
    reset(); R.has_rt=1; R.rt.n=2; R.rt.color[0]=&big; R.rt.color[1]=&b;
    R.rt.has_cview[0]=R.rt.has_cview[1]=1;
    R.rt.cview[0]=(view_t){.set_levels=1,.set_layers=1,.base_level=0,.nlevels=1,.min_layer=0,.nlayers=1};
    R.rt.cview[1]=(view_t){.set_levels=1,.set_layers=1,.base_level=0,.nlevels=1,.min_layer=0,.nlayers=1};
    chain nxt={0}; p_set_rt r1=R.rt; r1.cview[0].min_layer=r1.cview[1].min_layer=1; emit(&nxt,OP_SET_RT,&r1,sizeof r1); triangle(&nxt); emit(&nxt,OP_END,NULL,0);
    g_exec_next=nxt.p; sm_plan(p);
    CHECK("mismatched mip-level extents refuse slice merge",!g_sm_plan.on);
    R.rt.cview[0].base_level=1; r1.cview[0].base_level=1;
    nxt.n=0; emit(&nxt,OP_SET_RT,&r1,sizeof r1); triangle(&nxt); emit(&nxt,OP_END,NULL,0);
    g_exec_next=nxt.p; sm_plan(p);
    CHECK("matching mip-level extents (16x16 lv1 and 8x8 lv0) plan slice merge",!want_mrt || g_sm_plan.on);
    g_exec_next=NULL; g_sm_plan.on=0;
}
static void emit_lv_seg(chain *c, const tex_t *t, int lv, int sl) {
    float sz=(float)(8>>lv);
    p_viewports vp={.first=0,.n=1,.v={{0,0,sz,sz}}}; emit(c,OP_VIEWPORTS,&vp,sizeof vp);
    p_set_rt r={.n=1}; r.color[0]=t; r.has_cview[0]=1;
    r.cview[0]=(view_t){.set_levels=1,.set_layers=1,.base_level=(uint8_t)lv,.nlevels=1,.min_layer=(uint16_t)sl,.nlayers=1};
    emit(c,OP_SET_RT,&r,sizeof r); triangle(c);
}
// The op a level-grouped copy jumps back to when it ends (rg_plan's `end`): the copy is the segments, the tail, then one OP_JUMP. back: 0 the most recent copy, 1 the one before it
static const uint8_t *rg_end(int back) {
    const uint8_t *p=g_rg_buf[(g_rg_next-1-back+RG_BUFS)%RG_BUFS]; if(!p) return NULL;
    for(int guard=0;guard<4096;guard++) { op_hdr h; memcpy(&h,p,8); if(h.op==OP_JUMP) { const uint8_t *t; memcpy(&t,p+8,8); return t; } p+=h.size; }
    return NULL;
}
static void level_group(id<MTLLibrary> lib) {
    const uint8_t red[4]={255,0,0,255};
    tex_t t=texture_lv(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6,3);
    prog_t pg={0}; make_program(lib,&pg,"red");
    // Face by face in order 0, 2, 1 so the last original segment is level 1 (not the highest level), exercising last_lv post-run state preservation.
    const int lorder[3]={0,2,1};
    chain c={0}; bind(&c,&pg,3);
    for(int sl=0;sl<6;sl++) for(int i=0;i<3;i++) emit_lv_seg(&c,&t,lorder[i],sl);
    execute(&c); wait_sm_amp();
    layers_zero(&t,3,6);
    c.n-=8; uint64_t r0=g_rg_runs, c0=g_sm_ncont; execute(&c);
    int want=sm_on() && rg_on();
    CHECK("face-by-face multi-level run regroups once and merges all 3 levels",g_rg_runs-r0==(uint64_t)want && g_sm_ncont-c0==(uint64_t)(want?15:0));
    CHECK("every pixel of all 3 levels and 6 layers is red",
        !check_solid_2d_layers(&t,0,0,5,red) && !check_solid_2d_layers(&t,1,0,5,red) && !check_solid_2d_layers(&t,2,0,5,red));
    CHECK("post-run viewport and target match the last original segment (level 1, layer 5)",
        S.vp[0][2]==4.0f && S.vp[0][3]==4.0f && R.rt.has_cview[0] && R.rt.cview[0].base_level==1 && R.rt.cview[0].min_layer==5);

    // Guard 1: same opcode (OP_BIND_UBO) writing different slots across levels must refuse regrouping.
    chain bad_slot={0}; bind(&bad_slot,&pg,3);
    for(int sl=0;sl<6;sl++) for(int lv=0;lv<3;lv++) {
        p_bind_buf u={.stage=1,.index=(lv&1),.addr=0,.size=0};
        emit(&bad_slot,OP_BIND_UBO,&u,sizeof u);
        emit_lv_seg(&bad_slot,&t,lv,sl);
    }
    r0=g_rg_runs; execute(&bad_slot);
    CHECK("mismatched UBO slot across segments refuses level grouping",g_rg_runs==r0);

    // Guard 2: OP_BIND_TEX binding a texture whose storage overlaps the target must refuse regrouping; a disjoint texture is allowed.
    tex_t targ=texture_lv(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6,3);
    size_t pg_sz=(size_t)getpagesize(), msz=(targ.L.size+pg_sz-1)&~(pg_sz-1); if(msz<pg_sz) msz=pg_sz;
    void *m0=NULL, *m1=NULL;
    if(posix_memalign(&m0,pg_sz,msz) || posix_memalign(&m1,pg_sz,msz)) abort();
    memset(m0,0,msz); memset(m1,0,msz); mtl_pool_add(m0,msz); mtl_pool_add(m1,msz);
    targ.mem=m0;
    tex_t alias=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_RGBA8,1); alias.mem=(uint8_t *)m0+128; alias.L.size=256;
    tex_t disjoint=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_RGBA8,1); disjoint.mem=m1; disjoint.L.size=256;
    mtl_reg_tex(505,&alias,NULL); mtl_reg_tex(506,&disjoint,NULL);
    for(int use_alias=0;use_alias<2;use_alias++) {
        chain bt={0}; bind(&bt,&pg,3);
        p_bind_handles h={.stage=1,.first=0,.n=1,.h={use_alias?505u:506u}};
        for(int sl=0;sl<6;sl++) for(int lv=0;lv<3;lv++) {
            emit(&bt,OP_BIND_TEX,&h,sizeof h);
            emit_lv_seg(&bt,&targ,lv,sl);
        }
        r0=g_rg_runs; execute(&bt);
        CHECK(use_alias?"storage-aliasing OP_BIND_TEX refuses level grouping":"disjoint OP_BIND_TEX allows level grouping",
            g_rg_runs-r0==(uint64_t)(!use_alias && want));
    }
    mtl_pool_del(m0); mtl_pool_del(m1); free(m0); free(m1);

    // Guard 3: 3D texture levels must not enter level grouping.
    tex_t t3=texture_lv(NVN_TEXTURE_TARGET_3D,NVN_FORMAT_RGBA8,6,2);
    chain c3={0}; bind(&c3,&pg,3);
    for(int z=0;z<4;z++) for(int lv=0;lv<2;lv++) {
        p_set_rt r={.n=1}; r.color[0]=&t3; r.has_cview[0]=1;
        r.cview[0]=(view_t){.set_levels=1,.set_layers=1,.set_target=1,.base_level=(uint8_t)lv,.nlevels=1,.min_layer=(uint16_t)(z>>lv),.nlayers=1,.target=NVN_TEXTURE_TARGET_3D};
        emit(&c3,OP_SET_RT,&r,sizeof r); triangle(&c3);
    }
    r0=g_rg_runs; execute(&c3);
    CHECK("3D texture targets refuse level grouping",g_rg_runs==r0);

    // Occlusion queries open (Xenoblade Chronicles DE resets samples-passed at the head of every frame and reports at its tail): the run between the two still regroups, and the reported
    // samples passed is the same as without regrouping because the report sums every pass's visibility slot and all draws stay between the same reset and report. A samples-passed reset
    // inside the chain ends the scan there, so the draws before and after it regroup as two runs and a report at the end counts only the post-reset half.
    if(want) {
        int saved_rg=g_rg_mode, saved_counting=g_vis_counting, saved_need=g_vis_need, saved_on=g_vis_on;
        g_vis_on=1; g_vis_counting=1; g_vis_need=1;
        uint64_t reported[2][2];
        for(int on=0;on<2;on++) {
            g_rg_mode=on;
            chain cv={0}; bind(&cv,&pg,3);
            uint64_t type=NVN_COUNTER_TYPE_SAMPLES_PASSED; emit(&cv,OP_RESET_COUNTER,&type,sizeof type);
            for(int sl=0;sl<6;sl++) for(int i=0;i<3;i++) emit_lv_seg(&cv,&t,lorder[i],sl);
            emit(&cv,OP_REPORT_COUNTER,&(uint64_t[2]){type,(uint64_t)(uintptr_t)&reported[on][0]},16);
            memset(reported[on],0,sizeof reported[on]); layers_zero(&t,3,6);
            r0=g_rg_runs; uint64_t c0v=g_sm_ncont; execute(&cv);
            wait_sm_amp();
            CHECK(on?"the open-query run regroups once with DM_NVN_LEVEL_GROUP on":"the open-query run does not regroup with DM_NVN_LEVEL_GROUP=0",
                g_rg_runs-r0==(uint64_t)on && g_sm_ncont-c0v==(uint64_t)(on?15:0));
            if(on) CHECK("the open-query run's copy jumps back to the report",rg_end(0) && *(const uint32_t*)rg_end(0)==OP_REPORT_COUNTER);
            CHECK(on?"every pixel of all 3 levels and 6 layers is red with the query open and regrouping":"every pixel of all 3 levels and 6 layers is red with the query open and no regrouping",
                !check_solid_2d_layers(&t,0,0,5,red) && !check_solid_2d_layers(&t,1,0,5,red) && !check_solid_2d_layers(&t,2,0,5,red));
            layers_zero(&t,3,6);
        }
        CHECK("samples passed with regrouping equals samples passed without it",reported[1][0]==reported[0][0] && reported[0][0]>0);

        uint64_t reported_reset[2]={0,0};
        uint64_t type=NVN_COUNTER_TYPE_SAMPLES_PASSED;
        chain cq={0}; bind(&cq,&pg,3);
        for(int sl=0;sl<6;sl++) for(int i=0;i<3;i++) {
            if(sl==3 && i==0) emit(&cq,OP_RESET_COUNTER,&type,sizeof type);
            emit_lv_seg(&cq,&t,lorder[i],sl);
        }
        emit(&cq,OP_REPORT_COUNTER,&(uint64_t[2]){type,(uint64_t)(uintptr_t)&reported_reset[0]},16);
        r0=g_rg_runs; execute(&cq);
        CHECK("a samples-passed reset inside the chain ends the scan there: the draws before and after it regroup as two runs",g_rg_runs-r0==2);
        CHECK("the first of the two copies ends at the reset and the second at the report",
            rg_end(1) && *(const uint32_t*)rg_end(1)==OP_RESET_COUNTER && rg_end(0) && *(const uint32_t*)rg_end(0)==OP_REPORT_COUNTER);
        CHECK("the report after the mid-chain reset counts only the post-reset half of samples",reported_reset[0]*2==reported[0][0]);
        CHECK("every pixel of all 3 levels and 6 layers is red across the reset",
            !check_solid_2d_layers(&t,0,0,5,red) && !check_solid_2d_layers(&t,1,0,5,red) && !check_solid_2d_layers(&t,2,0,5,red));
        layers_zero(&t,3,6);
        g_rg_mode=saved_rg; g_vis_counting=saved_counting; g_vis_need=saved_need; g_vis_on=saved_on;
    }
}
// A draw into six layers of one level, a colour target per layer (fsp_plan): split into one draw per layer with one output each, every layer gets its own output.
// Target i is layer 5 - i, so the layer each output goes to is the attachment's, not the output's number. A fragment that may discard keeps its targets and gives the same pixels
static int faces_read(const tex_t *t) {   // layers holding anything but their output
    id<MTLTexture> mt=tex_mtl(t);
    id<MTLBuffer> out=[g_dev newBufferWithLength:6*256 options:MTLResourceStorageModeShared];
    if(!out) return 0x3f;   // no buffer: every layer counts as wrong
    id<MTLCommandBuffer> cb=[g_q commandBuffer]; id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    for(int sl=0;sl<6;sl++) [e copyFromTexture:mt sourceSlice:sl sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:out destinationOffset:sl*256 destinationBytesPerRow:32 destinationBytesPerImage:256];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    int bad=0; const uint8_t *bytes=out.contents;
    for(int sl=0;sl<6;sl++) { int k=5-sl; uint8_t want[4]={(uint8_t)(51*k),(uint8_t)(255-51*k),255,255};
        for(int i=0;i<64;i++) if(memcmp(bytes+sl*256+4*i,want,4)) { bad|=1<<sl; break; } }
    return bad;
}
static void faces(id<MTLLibrary> lib) {
    tex_t t=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    prog_t pg={0}; NvProg *p=make_program(lib,&pg,"six");
    p->sh[0]->fn=fn4_note(p->sh[0]->fn,lib,@"v",nil); p->sh[1]->fn=fn4_note(p->sh[1]->fn,lib,@"six",nil); p->sh[1]->rf.color_mask=0x3f;
    chain c={0}; bind(&c,&pg,3);
    p_set_rt r={.n=6}; for(int i=0;i<6;i++) { r.color[i]=&t; r.has_cview[i]=1; r.cview[i]=(view_t){.set_layers=1,.min_layer=5-i,.nlayers=1}; }
    emit(&c,OP_SET_RT,&r,sizeof r); triangle(&c);
    execute(&c);   // asks for the six pipelines, built in the background: this draw keeps its targets
    for(int i=0;i<g_sm_amp_n;i++) for(int k=0;k<2000;k++) { os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock); if(done) break; usleep(1000); }
    CHECK("six outputs land in their six layers before the split",!faces_read(&t));
    const char *sw=getenv("DM_NVN_FACE_SPLIT"); int on=!(sw && !strcmp(sw,"0"));   // 0: the same pixels with every draw kept whole
    c.n-=8; uint64_t before=g_fsp_npass; execute(&c);
    CHECK("a draw into six layers of one level is split",g_fsp_npass-before==(uint64_t)on);
    CHECK("each layer holds its own output after the split",!faces_read(&t));
    p->sh[1]->rf.may_discard=1; c.n-=8; before=g_fsp_npass; execute(&c);
    CHECK("a fragment that may discard keeps its targets",g_fsp_npass==before);
    CHECK("and gives the same layers",!faces_read(&t));
}

// Face-split draws of one level size into other textures or layers join the first one's pass (fsm_plan, DM_NVN_FACE_MERGE), passing over draws into another level: X level 0,
// X level 1, then the halves of Y (layers 0-5 and 6-11) at levels 0 and 1, the order Mario Kart World's three cube chains come in. Two passes of three attachments instead of six,
// and every layer of both levels holds its own output (the textures are cleared to zero first, so a draw that went nowhere shows)
static tex_t texture_lv(int target, int format, int layers, int levels) { tex_t t=texture(target,format,layers); t.d.levels=levels; nvn_tex_layout(&t.d,&t.L); return t; }
static int layers_read(const tex_t *t, int level, int base, const uint8_t *solid) {
    id<MTLTexture> mt=tex_mtl(t); NSUInteger w=MAX(8u>>level,1u); NSUInteger img=w*w*4;
    id<MTLBuffer> out=[g_dev newBufferWithLength:img*6 options:MTLResourceStorageModeShared]; if(!out) return 0x3f;
    id<MTLCommandBuffer> cb=[g_q commandBuffer]; id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    for(int s=0;s<6;s++) [e copyFromTexture:mt sourceSlice:(NSUInteger)(base+s) sourceLevel:(NSUInteger)level sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(w,w,1) toBuffer:out destinationOffset:(NSUInteger)s*img destinationBytesPerRow:w*4 destinationBytesPerImage:img];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    int bad=0; const uint8_t *bytes=out.contents;
    for(int s=0;s<6;s++) { int k=5-s; uint8_t want[4]={(uint8_t)(51*k),(uint8_t)(255-51*k),255,255};
        for(NSUInteger i=0;i<w*w;i++) if(memcmp(bytes+(NSUInteger)s*img+4*i,solid ? solid : want,4)) { bad|=1<<s; break; } }
    return bad;
}
static void layers_zero(const tex_t *t, int levels, int layers) {
    id<MTLTexture> mt=tex_mtl(t); id<MTLCommandBuffer> cb=[g_q commandBuffer];
    for(int l=0;l<levels;l++) for(int s=0;s<layers;s++) { MTLRenderPassDescriptor *d=[MTLRenderPassDescriptor renderPassDescriptor];
        d.colorAttachments[0].texture=mt; d.colorAttachments[0].level=(NSUInteger)l; d.colorAttachments[0].slice=(NSUInteger)s;
        d.colorAttachments[0].loadAction=MTLLoadActionClear; d.colorAttachments[0].clearColor=MTLClearColorMake(0,0,0,0); d.colorAttachments[0].storeAction=MTLStoreActionStore;
        [[cb renderCommandEncoderWithDescriptor:d] endEncoding]; }
    [cb commit]; [cb waitUntilCompleted];
}
static void faces_target(chain *c, const tex_t *t, int level, int base) {
    p_set_rt r={.n=6}; for(int i=0;i<6;i++) { r.color[i]=t; r.has_cview[i]=1; r.cview[i]=(view_t){.set_levels=1,.set_layers=1,.base_level=(uint8_t)level,.nlevels=1,.min_layer=(uint16_t)(base+5-i),.nlayers=1}; }
    emit(c,OP_SET_RT,&r,sizeof r);
}
static void merges(id<MTLLibrary> lib) {
    tex_t x=texture_lv(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6,2), y=texture_lv(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,12,2);
    prog_t pg={0}; NvProg *p=make_program(lib,&pg,"six");
    p->sh[0]->fn=fn4_note(p->sh[0]->fn,lib,@"v",nil); p->sh[1]->fn=fn4_note(p->sh[1]->fn,lib,@"six",nil); p->sh[1]->rf.color_mask=0x3f;
    chain c={0}; bind(&c,&pg,3);
    const struct { const tex_t *t; int level, base; } order[6]={{&x,0,0},{&x,1,0},{&y,0,0},{&y,1,0},{&y,0,6},{&y,1,6}};
    for(int i=0;i<6;i++) { faces_target(&c,order[i].t,order[i].level,order[i].base); triangle(&c); }
    execute(&c);   // the pipelines, if this program's are not built yet
    for(int i=0;i<g_sm_amp_n;i++) for(int k=0;k<2000;k++) { os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock); if(done) break; usleep(1000); }
    const char *fs=getenv("DM_NVN_FACE_SPLIT"), *fm=getenv("DM_NVN_FACE_MERGE"); int split=!(fs && !strcmp(fs,"0")), on=split && !(fm && !strcmp(fm,"0"));
    layers_zero(&x,2,6); layers_zero(&y,2,12);
    c.n-=8; uint64_t p0=g_fsp_npass, m0=g_fsm_npass, d0=g_fsm_moved; execute(&c);
    CHECK("face-split draws of one level size into other textures and layers join the first one's pass",g_fsm_npass-m0==(uint64_t)(on?2:0) && g_fsm_moved-d0==(uint64_t)(on?4:0));
    CHECK("six face-split draws in two passes, passing over the other level's",g_fsp_npass-p0==(uint64_t)(split?(on?2:6):0));
    CHECK("every layer of both levels holds its own output",!layers_read(&x,0,0,NULL) && !layers_read(&x,1,0,NULL) && !layers_read(&y,0,0,NULL) && !layers_read(&y,0,6,NULL) && !layers_read(&y,1,0,NULL) && !layers_read(&y,1,6,NULL));
    CHECK("no moved draw is left for a later submission",g_fsm_ntaken==0);
}

// Face-split pipelines (fsp_plan, FSP_MARK) keep bounded storage length-table tests (k.sb_checked = 255 -> dm_sb_fits = 0u),
// so draw_body and fsm_encode must set g_args_sblen_keep = 1 and populate sblen instead of skipping it (even when a prior
// normal draw cached an sblen-skipped argument block for the same shader in the same submission).
static void faces_sb_fits(id<MTLLibrary> lib) {
    size_t pool_sz = 64u << 10;
    uint32_t *pm = NULL;
    if (posix_memalign((void **)&pm, (size_t)getpagesize(), pool_sz)) abort();
    memset(pm, 0, pool_sz);
    pm[0] = 0xff0000ffu;   // RGBA8 red
    pm[64] = 0xff00ff00u;  // RGBA8 green
    mtl_pool_add(pm, pool_sz);

    tex_t plain = texture(NVN_TEXTURE_TARGET_2D, NVN_FORMAT_RGBA8, 1);
    tex_t a = texture(NVN_TEXTURE_TARGET_2D_ARRAY, NVN_FORMAT_RGBA8, 6);
    tex_t b = texture(NVN_TEXTURE_TARGET_2D_ARRAY, NVN_FORMAT_RGBA8, 6);
    prog_t pg = {0};
    NvProg *p = make_program(lib, &pg, "six_sb");
    NvShader *fs = p->sh[1];
    p->sh[0]->fn = fn4_note(p->sh[0]->fn, lib, @"v", nil);
    NSError *fe = nil;
    fs->fn = fn_load(lib, @"six_sb", &fe);
    CHECK("six_sb loads with DMSH_SB_FITS_FC", fs->fn != nil && (fn_host_mask(fs->fn) & FC_HOST_SB_FITS) != 0);
    fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len = fs->ae.encodedLength;
    fs->rf.color_mask = 0x3f; fs->rf.sblen = 1; fs->rf.sblen_fits = 1; fs->rf.nb = 2;
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_UBOP, .reg = 0, .aid = 0, .sbx = 1};
    fs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBLEN, .aid = 1};

    p_bind_buf u_red = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)&pm[0], .size = 16};
    p_bind_buf u_grn = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)&pm[64], .size = 16};
    // Warm the 6 FSP_MARK pipelines in the background.
    {
        chain c = {0};
        bind(&c, &pg, 3);
        emit(&c, OP_BIND_UBO, &u_red, sizeof u_red);
        faces_target(&c, &a, 0, 0);
        triangle(&c);
        execute(&c);
        for (int i = 0; i < g_sm_amp_n; i++) for (int k = 0; k < 2000; k++) {
            os_unfair_lock_lock(&g_sm_amp_lock); int done = g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock);
            if (done) break;
            usleep(1000);
        }
    }
    const char *fsw = getenv("DM_NVN_FACE_SPLIT"), *fmw = getenv("DM_NVN_FACE_MERGE");
    int split = !(fsw && !strcmp(fsw, "0")), merge = split && !(fmw && !strcmp(fmw, "0"));
    layers_zero(&a, 1, 6); layers_zero(&b, 1, 6);

    // Same submission: normal draw first (caches an sblen-skipped block on fs), then two face-split draws (draw_body + fsm_encode).
    chain c = {0};
    bind(&c, &pg, 3);
    emit(&c, OP_BIND_UBO, &u_red, sizeof u_red);
    rt(&c, &plain, -1, NULL); triangle(&c);
    faces_target(&c, &a, 0, 0); triangle(&c);
    emit(&c, OP_BIND_UBO, &u_grn, sizeof u_grn);
    faces_target(&c, &b, 0, 0); triangle(&c);
    uint64_t p0 = g_fsp_npass, m0 = g_fsm_moved;
    execute(&c);

    const uint8_t red[] = {255, 0, 0, 255}, green[] = {0, 255, 0, 255};
    CHECK("face-split pass runs for dm_sb_fits shader", g_fsp_npass - p0 == (uint64_t)(split ? (merge ? 1 : 2) : 0));
    CHECK("second face-split draw joins via fsm_encode", g_fsm_moved - m0 == (uint64_t)(merge ? 1 : 0));
    CHECK("face-split draw reads bounded storage with live sblen (red)", !layers_read(&a, 0, 0, red));
    CHECK("merged face-split draw reads bounded storage with live sblen (green)", !layers_read(&b, 0, 0, green));
    mtl_pool_del(pm);
    free(pm);
}

static void merge_read_order(id<MTLLibrary> lib) {
    tex_t x=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_RGBA8,1);
    tex_t a=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    tex_t c=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    prog_t sample={0}, writer={0};
    NvProg *p=make_program(lib,&sample,"six_read");
    make_program(lib,&writer,"red");
    NvShader *fs=p->sh[1];
    p->sh[0]->fn=fn4_note(p->sh[0]->fn,lib,@"v",nil);
    fs->fn=fn4_note(fs->fn,lib,@"six_read",nil);
    fs->ae=[fs->fn newArgumentEncoderWithBufferIndex:0]; fs->arg_len=fs->ae.encodedLength;
    fs->rf.color_mask=0x3f; fs->rf.nb=1;
    fs->rf.b[0]=(nvn_rbind){.kind=NVN_RB_TEX,.reg=0,.aid=0,.dtt=MTLTextureType2D};

    NVNtexturePool pools[2];
    CHECK("two descriptor pools initialize",h_nvnTexturePoolInitialize(&pools[0],NULL,0,256) && h_nvnTexturePoolInitialize(&pools[1],NULL,0,256));
    tex_t decoy=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_RGBA8,1);
    for(int i=0;i<2;i++) {
        p_set_pool pool={.pool=(dpool_t *)&pools[i]};
        mtl_reg_tex(nvn_dpool_base(pool.pool,1)+3,&x,NULL);
        if(i) mtl_reg_tex(3,&decoy,NULL);
        chain list={0}; emit(&list,OP_SET_TEX_POOL,&pool,sizeof pool);
        p_bind_handles h={.stage=1,.n=1,.h={3}};
        emit(&list,OP_BIND_TEX,&h,sizeof h);
        bind(&list,&sample,3); faces_target(&list,&a,0,0); triangle(&list);
        bind(&list,&writer,3); rt(&list,&x,-1,NULL); triangle(&list);
        bind(&list,&sample,3); faces_target(&list,&c,0,0); triangle(&list);
        execute(&list);
        for(int j=0;j<g_sm_amp_n;j++) for(int k=0;k<2000;k++) {
            os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[j].done; os_unfair_lock_unlock(&g_sm_amp_lock);
            if(done) break;
            usleep(1000);
        }
        layers_zero(&x,1,1);
        list.n-=8;
        uint64_t before=g_fsm_moved;
        execute(&list);
        CHECK("a repeated read after a write cannot move into the first draw's pass",g_fsm_moved==before);
        const uint8_t black[]={0,0,0,0}, red[]={255,0,0,255};
        CHECK("the first draw reads before the write",!layers_read(&a,0,0,black));
        CHECK("the last draw reads after the write",!layers_read(&c,0,0,red));
    }
}

static int cpu_layers_read(const tex_t *t, int level, int base, const uint8_t *solid) {
    unsigned w=MAX(8u>>level,1u); uint8_t lin[8*8*4]; int bad=0;
    for(int s=0;s<6;s++) {
        memset(lin,0xEE,sizeof lin);
        if(nvn_deswizzle(&t->d,(unsigned)level,(unsigned)(base+s),t->mem,lin,w*4)) { bad|=1<<s; continue; }
        int k=5-s; uint8_t want[4]={(uint8_t)(51*k),(uint8_t)(255-51*k),255,255};
        for(unsigned i=0;i<w*w;i++) if(memcmp(lin+4*i,solid ? solid : want,4)) { bad|=1<<s; break; }
    }
    return bad;
}
static void merges_cpu_visible(id<MTLLibrary> lib) {
    // 1. 8-way face-split merge on CPU-visible cubemap/array targets: alternating lv0 / lv1 across 8 textures (16 draws) collapses into 2 passes of 8 attachments,
    //    and every layer of every level mirrors back to guest CPU-visible storage via rt_mirror_defer / rt_mirror_drain.
    size_t pool_sz=2u<<20; void *mem=NULL;
    if(posix_memalign(&mem,getpagesize(),pool_sz)) abort();
    memset(mem,0,pool_sz); mtl_pool_add(mem,pool_sz); nvn_dirty_add_range(mem,pool_sz);
    pool_t pool={.magic=MAGIC('P','O','O','L'),.mem=mem,.size=pool_sz,.flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED|NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    tex_t ts[8]; size_t off=0;
    for(int i=0;i<8;i++) {
        ts[i]=texture_lv(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6,2);
        ts[i].pool=&pool; ts[i].off=(int64_t)off; ts[i].mem=(uint8_t *)mem+off;
        off=(off+ts[i].L.size+4095u)&~(size_t)4095u;
        mtl_tex_init(&ts[i]);
    }
    prog_t pg={0}; NvProg *p=make_program(lib,&pg,"six");
    p->sh[0]->fn=fn4_note(p->sh[0]->fn,lib,@"v",nil); p->sh[1]->fn=fn4_note(p->sh[1]->fn,lib,@"six",nil); p->sh[1]->rf.color_mask=0x3f;
    chain c={0}; bind(&c,&pg,3);
    for(int i=0;i<8;i++) for(int lv=0;lv<2;lv++) { faces_target(&c,&ts[i],lv,0); triangle(&c); }
    execute(&c);
    for(int i=0;i<g_sm_amp_n;i++) for(int k=0;k<2000;k++) { os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock); if(done) break; usleep(1000); }
    const char *fs=getenv("DM_NVN_FACE_SPLIT"), *fm=getenv("DM_NVN_FACE_MERGE");
    int split=!(fs && !strcmp(fs,"0")), on=split && !(fm && !strcmp(fm,"0"));
    for(int i=0;i<8;i++) layers_zero(&ts[i],2,6);
    memset(mem,0,off);
    c.n-=8; uint64_t p0=g_fsp_npass, m0=g_fsm_npass, d0=g_fsm_moved, st0=g_gsb_stores;
    execute(&c);
    CHECK("8 CPU-visible two-level face-split textures collapse into 2 passes of 8 attachments",
          g_fsp_npass-p0==(uint64_t)(split?(on?2:16):0) && g_fsm_npass-m0==(uint64_t)(on?2:0) && g_fsm_moved-d0==(uint64_t)(on?14:0));
    CHECK("all 16 CPU-visible face-split subresources mirror back to guest storage",g_gsb_stores-st0==16);
    int gpu_bad=0, cpu_bad=0;
    for(int i=0;i<8;i++) for(int lv=0;lv<2;lv++) { gpu_bad|=layers_read(&ts[i],lv,0,NULL); cpu_bad|=cpu_layers_read(&ts[i],lv,0,NULL); }
    CHECK("every layer of all 8 CPU-visible textures matches in Metal and guest storage",!gpu_bad && !cpu_bad);

    // 2. 64 B/px tile-memory cap: 5 RGBA32Float (16 B/px) targets merge at most 4-way (3 joined + 1 base = 64 B/px), leaving the 5th in a second pass.
    tex_t f32[5];
    for(int i=0;i<5;i++) { f32[i]=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA32F,6); mtl_tex_init(&f32[i]); }
    chain c32={0}; bind(&c32,&pg,3);
    for(int i=0;i<5;i++) { faces_target(&c32,&f32[i],0,0); triangle(&c32); }
    execute(&c32);
    for(int i=0;i<g_sm_amp_n;i++) for(int k=0;k<2000;k++) { os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock); if(done) break; usleep(1000); }
    c32.n-=8; p0=g_fsp_npass; m0=g_fsm_npass; d0=g_fsm_moved; execute(&c32);
    CHECK("RGBA32Float (16 B/px) caps face-merge at 4 attachments (64 B/px)",
          g_fsp_npass-p0==(uint64_t)(split?(on?2:5):0) && g_fsm_npass-m0==(uint64_t)(on?1:0) && g_fsm_moved-d0==(uint64_t)(on?3:0));

    // 3. Deferred writeback hazard on a joined draw: pass 1 draws red into CPU-visible w (deferred in g_rtmd), then pass 2 merges a (reads zero UBO) and c (reads w's backing
    //    memory as a UBO). g_fsm_drain must drain g_rtmd before pass 2 so joined draw c sees red instead of zeros.
    size_t woff=off, zoff=(off+65536u)&~(size_t)4095u;
    tex_t w=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_RGBA8,1);
    w.pool=&pool; w.off=(int64_t)woff; w.mem=(uint8_t *)mem+woff; mtl_tex_init(&w);
    tex_t a=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6), b=texture(NVN_TEXTURE_TARGET_2D_ARRAY,NVN_FORMAT_RGBA8,6);
    prog_t wpg={0}, upg={0}; make_program(lib,&wpg,"red");
    NvProg *up=make_program(lib,&upg,"six_ubo");
    up->sh[0]->fn=fn4_note(up->sh[0]->fn,lib,@"v",nil); up->sh[1]->fn=fn4_note(up->sh[1]->fn,lib,@"six_ubo",nil);
    up->sh[1]->ae=[up->sh[1]->fn newArgumentEncoderWithBufferIndex:0]; up->sh[1]->arg_len=up->sh[1]->ae.encodedLength;
    up->sh[1]->rf.color_mask=0x3f; up->sh[1]->rf.nb=1;
    up->sh[1]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_CBUF,.reg=0,.aid=0};
    chain ch={0};
    bind(&ch,&wpg,3); rt(&ch,&w,-1,NULL); triangle(&ch);
    bind(&ch,&upg,3);
    p_bind_buf uz={.stage=1,.index=0,.addr=(uint64_t)((uint8_t *)mem+zoff),.size=16};
    p_bind_buf uw={.stage=1,.index=0,.addr=(uint64_t)w.mem,.size=16};
    emit(&ch,OP_BIND_UBO,&uz,sizeof uz); faces_target(&ch,&a,0,0); triangle(&ch);
    emit(&ch,OP_BIND_UBO,&uw,sizeof uw); faces_target(&ch,&b,0,0); triangle(&ch);
    execute(&ch);
    for(int i=0;i<g_sm_amp_n;i++) for(int k=0;k<2000;k++) { os_unfair_lock_lock(&g_sm_amp_lock); int done=g_sm_amp[i].done; os_unfair_lock_unlock(&g_sm_amp_lock); if(done) break; usleep(1000); }
    layers_zero(&w,1,1); layers_zero(&a,1,6); layers_zero(&b,1,6);
    memset((uint8_t *)mem+woff,0,w.L.size); memset((uint8_t *)mem+zoff,0,256);
    ch.n-=8; d0=g_fsm_moved; execute(&ch);
    const uint8_t black[]={0,0,0,0}, red[]={255,0,0,255};
    CHECK("joined draw reading deferred CPU-visible target storage joins safely after draining g_rtmd",
          g_fsm_moved-d0==(uint64_t)(on?1:0) && !layers_read(&a,0,0,black) && !layers_read(&b,0,0,red));

    // 4. Open samples-passed occlusion query: face-merge still merges between reset and report, fsp_encode counts once per draw (matching un-split MRT),
    //    and a mid-run OP_RESET_COUNTER stops fsm_plan so pre-reset and post-reset draws never cross the reset.
    {
        int saved_counting=g_vis_counting, saved_need=g_vis_need, saved_on=g_vis_on;
        uint64_t type=NVN_COUNTER_TYPE_SAMPLES_PASSED, rep_full[2]={0,0}, rep_mid[2]={0,0};
        chain cq={0}; bind(&cq,&pg,3);
        emit(&cq,OP_RESET_COUNTER,&type,sizeof type);
        for(int i=0;i<4;i++) for(int lv=0;lv<2;lv++) { faces_target(&cq,&ts[i],lv,0); triangle(&cq); }
        emit(&cq,OP_REPORT_COUNTER,&(uint64_t[2]){type,(uint64_t)(uintptr_t)&rep_full[0]},16);
        p0=g_fsp_npass; m0=g_fsm_npass; d0=g_fsm_moved; execute(&cq);
        CHECK("face-merge still merges while samples-passed counting is open",
              g_fsp_npass-p0==(uint64_t)(split?(on?2:8):0) && g_fsm_npass-m0==(uint64_t)(on?2:0) && g_fsm_moved-d0==(uint64_t)(on?6:0));
        CHECK("face-split/merge counts exact 1x samples passed (4*64 + 4*16 = 320)",rep_full[0]==320);

        chain cm={0}; bind(&cm,&pg,3);
        emit(&cm,OP_RESET_COUNTER,&type,sizeof type);
        for(int i=0;i<4;i++) {
            if(i==2) emit(&cm,OP_RESET_COUNTER,&type,sizeof type);
            for(int lv=0;lv<2;lv++) { faces_target(&cm,&ts[i],lv,0); triangle(&cm); }
        }
        emit(&cm,OP_REPORT_COUNTER,&(uint64_t[2]){type,(uint64_t)(uintptr_t)&rep_mid[0]},16);
        p0=g_fsp_npass; m0=g_fsm_npass; d0=g_fsm_moved; execute(&cm);
        CHECK("mid-run samples-passed reset stops face-merge at the boundary",
              g_fsp_npass-p0==(uint64_t)(split?(on?4:8):0) && g_fsm_npass-m0==(uint64_t)(on?4:0) && g_fsm_moved-d0==(uint64_t)(on?4:0));
        CHECK("report after mid-run reset counts only the post-reset half (160)",rep_mid[0]==160);
        g_vis_counting=saved_counting; g_vis_need=saved_need; g_vis_on=saved_on;
    }

    for(int i=0;i<8;i++) mtl_tex_release(&ts[i]);
    for(int i=0;i<5;i++) mtl_tex_release(&f32[i]);
    mtl_tex_release(&w); mtl_tex_release(&a); mtl_tex_release(&b);
    mtl_alias_drop_pool(&pool); nvn_dirty_remove_range(mem); mtl_pool_del(mem); free(mem);
}

static void hoists(id<MTLLibrary> lib) {
    prog_t pg={0}, cp={.serial=910000}; make_program(lib,&pg,"red");
    NvProg *cs=[NvProg new]; cs->sh[5]=[NvShader new]; cs->sh[5]->stage=5;
    cs->sh[5]->rf.tg[0]=cs->sh[5]->rf.tg[1]=cs->sh[5]->rf.tg[2]=1;
    cs->sh[5]->fn=[lib newFunctionWithName:@"compute_one"];
    cs->sh[5]->ae=[cs->sh[5]->fn newArgumentEncoderWithBufferIndex:0];
    cs->sh[5]->rf.nb=1; cs->sh[5]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.rw=1,.reg=0,.aid=0};
    serial_put(cp.serial,cs);
    void *mem=NULL; if(posix_memalign(&mem,getpagesize(),getpagesize())) abort(); memset(mem,0,getpagesize()); mtl_pool_add(mem,getpagesize());
    tex_t t=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_RGBA8,1);
    for(int hazard=0;hazard<3;hazard++) {   // 1: a barrier of every bit; 2: the barriers a particle dispatch comes between (Link's Awakening: 0x20 before, 0x1 after)
        chain c={0}; memset(mem,0,4); rt(&c,&t,-1,NULL); bind(&c,&pg,3); bind(&c,&cp,32);
        p_bind_buf b={.stage=5,.index=0,.addr=(uint64_t)mem,.size=4}; emit(&c,OP_BIND_SSBO,&b,sizeof b);

        triangle(&c);
        if(hazard) { uint32_t bits=hazard==1?~0u:0x20u; emit(&c,OP_BARRIER,&bits,sizeof bits); }
        p_dispatch d={.x=1,.y=1,.z=1}; emit(&c,OP_DISPATCH,&d,sizeof d);
        if(hazard==2) { uint32_t bits=1; emit(&c,OP_BARRIER,&bits,sizeof bits); triangle(&c); bits=0x20; emit(&c,OP_BARRIER,&bits,sizeof bits); emit(&c,OP_DISPATCH,&d,sizeof d); bits=1; emit(&c,OP_BARRIER,&bits,sizeof bits); }
        triangle(&c);
        uint64_t before=g_csh_moved, bars=g_dbar_game, passes=g_stat_pass; execute(&c);
        CHECK(hazard==1?"explicit game barrier prevents hoist":hazard?"dispatches between ordering barriers hoisted":"independent dispatch hoisted once",g_csh_moved-before==(uint64_t)(cshoist_on() ? hazard==1?0:hazard?2:1 : 0));
        if(hazard==2 && cshoist_on()) { CHECK("moved dispatches keep the game's barrier between them",!dbar_game() || g_dbar_game-bars==1); CHECK("one pass across both dispatches",g_stat_pass-passes==1); }
        CHECK("compute writes expected shared memory",*(uint32_t *)mem==73);
    }
    {   // Rasterized transform feedback draws write capture buffers: a compute dispatch reading a later capture across an ordering barrier must not hoist ahead of it.
        prog_t tfpg={0}, copy_cp={.serial=910001}; NvProg *tfpr=make_program(lib,&tfpg,"red");
        tfpr->sh[0]->tf_fn=[lib newFunctionWithName:@"v_tf"]; tfpr->sh[0]->tf_stride[0]=4;
        NvProg *ccs=[NvProg new]; ccs->sh[5]=[NvShader new]; ccs->sh[5]->stage=5;
        ccs->sh[5]->rf.tg[0]=ccs->sh[5]->rf.tg[1]=ccs->sh[5]->rf.tg[2]=1;
        ccs->sh[5]->fn=[lib newFunctionWithName:@"compute_copy"];
        ccs->sh[5]->ae=[ccs->sh[5]->fn newArgumentEncoderWithBufferIndex:0];
        ccs->sh[5]->rf.nb=2;
        ccs->sh[5]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=0,.aid=0};
        ccs->sh[5]->rf.b[1]=(nvn_rbind){.kind=NVN_RB_SBUFP,.rw=1,.reg=1,.aid=1};
        serial_put(copy_cp.serial,ccs);
        uint32_t *tf_cap=(uint32_t *)((uint8_t *)mem+512), *tf_out=(uint32_t *)((uint8_t *)mem+640);
        memset(tf_cap,0,64); *tf_out=0;
        chain c={0}; rt(&c,&t,-1,NULL); bind(&c,&tfpg,3); bind(&c,&copy_cp,32);
        p_bind_buf s0={.stage=5,.index=0,.addr=(uint64_t)(tf_cap+3),.size=4}, s1={.stage=5,.index=1,.addr=(uint64_t)tf_out,.size=4};
        emit(&c,OP_BIND_SSBO,&s0,sizeof s0); emit(&c,OP_BIND_SSBO,&s1,sizeof s1);
        p_tf_bind tb={.index=0,.addr=(uint64_t)tf_cap,.size=64}; emit(&c,OP_TF_BIND,&tb,sizeof tb);
        p_tf_state begin={.what=0}, end={.what=1}; emit(&c,OP_TF_STATE,&begin,sizeof begin);
        triangle(&c); triangle(&c);
        uint32_t bits=NVN_BARRIER_ORDER_PRIMITIVES_BIT|NVN_BARRIER_INVALIDATE_SHADER_BIT; emit(&c,OP_BARRIER,&bits,sizeof bits);
        p_dispatch d={.x=1,.y=1,.z=1}; emit(&c,OP_DISPATCH,&d,sizeof d);
        emit(&c,OP_TF_STATE,&end,sizeof end);
        uint64_t before=g_csh_moved; execute(&c);
        CHECK("rasterized transform feedback prevents compute hoist",g_csh_moved==before);
        CHECK("compute dispatch reads second transform feedback capture",*tf_out==73);
    }
    // Drive the production scanner with stencil writes and a stencil-only read.
    tex_t ds=texture(NVN_TEXTURE_TARGET_2D,NVN_FORMAT_DEPTH32F_STENCIL8,1);
    view_t view={.set_dsmode=1,.dsmode=NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL}; mtl_reg_tex(502,&ds,&view);
    cs->sh[5]->rf.nb=2; cs->sh[5]->rf.b[1]=(nvn_rbind){.kind=NVN_RB_TEX,.reg=0,.aid=1};
    reset(); R.has_rt=1; R.rt.n=1; R.rt.color[0]=&t; R.rt.depth=&ds;
    S.cprog=&cp; S.tex[5][0]=502; S.ssbo[5][0]=(typeof(S.ssbo[5][0])){.addr=(uint64_t)mem,.size=4};
    S.ds.dw=0; S.ds.st=1; S.ds.zpass_f=NVN_STENCIL_OP_REPLACE; S.st_wmask[0]=255;
    chain next={0}; p_dispatch d={.x=1,.y=1,.z=1}; emit(&next,OP_DISPATCH,&d,sizeof d); emit(&next,OP_END,NULL,0);
    p_draw dw={.prim=NVN_DRAW_PRIMITIVE_TRIANGLES,.count=3};
    uint64_t before=g_csh_moved; mtl_sub_begin(); g_exec_next=next.p; cs_hoist_try(prog_get(&pg),&dw,NULL); mtl_sub_commit(); mtl_drain();
    CHECK("stencil read stays after stencil-writing draw",g_csh_moved==before);
    // A pass that ends after its scan (a snapshot, a write) opens again before the dispatch it moved: the next scan finds the dispatch already run
    if(cshoist_on()) {
        cs->sh[5]->rf.nb=1; S.ds.st=0; S.tex[5][0]=0; g_csh_n=0; before=g_csh_moved;
        mtl_sub_begin(); g_exec_next=next.p; cs_hoist_try(prog_get(&pg),&dw,NULL); CHECK("dispatch moved by the first scan",g_csh_moved==before+1 && g_csh_n==1);
        cs_hoist_try(prog_get(&pg),&dw,NULL); mtl_sub_commit(); mtl_drain();
        CHECK("a second scan does not run it again",g_csh_moved==before+1 && g_csh_n==1 && csh_take(g_csh_op[0]) && !g_csh_n);
        // SetRenderEnable (mode >= 2) and unrelated SetRenderEnableConditional (mode < 2) allow hoisting; conditional reading compute-written memory blocks it.
        chain rc_ok={0}; p_render_cond rce={.mode=2}; emit(&rc_ok,OP_RENDER_COND,&rce,sizeof rce); emit(&rc_ok,OP_DISPATCH,&d,sizeof d); emit(&rc_ok,OP_END,NULL,0);
        g_csh_n=0; before=g_csh_moved;
        mtl_sub_begin(); g_exec_next=rc_ok.p; cs_hoist_try(prog_get(&pg),&dw,NULL); mtl_sub_commit(); mtl_drain();
        CHECK("dispatch hoists across OP_RENDER_COND enable",g_csh_moved==before+1 && g_csh_n==1 && csh_take(g_csh_op[0]) && !g_csh_n);
        chain rc_cond_ok={0}; p_render_cond rcc_ok={.addr=(uint64_t)mem+256,.mode=1}; emit(&rc_cond_ok,OP_RENDER_COND,&rcc_ok,sizeof rcc_ok); emit(&rc_cond_ok,OP_DISPATCH,&d,sizeof d); emit(&rc_cond_ok,OP_END,NULL,0);
        g_csh_n=0; before=g_csh_moved;
        mtl_sub_begin(); g_exec_next=rc_cond_ok.p; cs_hoist_try(prog_get(&pg),&dw,NULL); mtl_sub_commit(); mtl_drain();
        CHECK("dispatch hoists across unrelated OP_RENDER_COND conditional",g_csh_moved==before+1 && g_csh_n==1 && csh_take(g_csh_op[0]) && !g_csh_n);
        chain rc_cond_hit={0}; p_render_cond rcc_hit={.addr=(uint64_t)mem,.mode=1}; emit(&rc_cond_hit,OP_RENDER_COND,&rcc_hit,sizeof rcc_hit); emit(&rc_cond_hit,OP_DISPATCH,&d,sizeof d); emit(&rc_cond_hit,OP_END,NULL,0);
        g_csh_n=0; before=g_csh_moved;
        mtl_sub_begin(); g_exec_next=rc_cond_hit.p; cs_hoist_try(prog_get(&pg),&dw,NULL); mtl_sub_commit(); mtl_drain();
        CHECK("conditional render report written by dispatch blocks hoist",g_csh_moved==before && !g_csh_n);
        cs->sh[5]->rf.nb=2;
    }
    g_exec_next=NULL;
    reset(); csh_rng ranges[CSH_RN]; int nr=0;
    {   // a storage buffer a draw only reads is listed once and compared with the dispatch's writes; one it may write refuses the move
        NvProg *sp=[NvProg new]; sp->sh[1]=[NvShader new]; sp->sh[1]->stage=1; sp->sh[1]->rf.nb=1; sp->sh[1]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=0};
        S.ssbo[1][0]=(typeof(S.ssbo[1][0])){.addr=(uint64_t)mem,.size=64}; csh_rng wr={(uint64_t)mem+32,(uint64_t)mem+36}, off={(uint64_t)mem+64,(uint64_t)mem+68};
        CHECK("read-only storage buffer of a draw is listed",csh_draw_reads(sp,&dw,NULL,ranges,&nr) && csh_draw_reads(sp,&dw,NULL,ranges,&nr) && nr==1 && csh_hit(&wr,1,ranges,nr) && !csh_hit(&off,1,ranges,nr));
        sp->sh[1]->rf.b[0].rw=1; CHECK("a storage buffer a draw may write prevents hoist",!csh_draw_reads(sp,&dw,NULL,ranges,&nr));
        reset(); nr=0;
    }
    p_draw_idx indirect={.prim=NVN_DRAW_PRIMITIVE_TRIANGLES,.ibuf=(uint64_t)mem,.ind=(uint64_t)mem+512};
    CHECK("unknown indirect index range prevents hoist",!csh_draw_reads(prog_get(&pg),NULL,&indirect,ranges,&nr));
    S.tf_on=1; nr=0;
    CHECK("active transform feedback prevents hoist",!csh_draw_reads(prog_get(&pg),&dw,NULL,ranges,&nr));
    S.tf_on=0;
    tex_t linear=t; linear.mem=mem; linear.d.flags=NVN_TEXTURE_FLAGS_LINEAR; linear.d.target=NVN_TEXTURE_TARGET_2D; linear.L.size=256;
    mtl_reg_tex(503,&linear,NULL); S.tex[1][0]=503;
    NvProg *drawpr=prog_get(&pg); drawpr->sh[1]->rf.nb=1; drawpr->sh[1]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_TEX,.reg=0};
    nr=0; int known=csh_draw_reads(drawpr,&dw,NULL,ranges,&nr);
    csh_rng write={(uint64_t)mem+128,(uint64_t)mem+132};
    CHECK("sampled linear storage conflicts with compute write",!known || csh_hit(ranges,nr,&write,1));
    drawpr->sh[1]->rf.b[0].kind=NVN_RB_TEXU; nr=0;
    CHECK("unresolved draw texture storage prevents hoist",!csh_draw_reads(drawpr,&dw,NULL,ranges,&nr));
    R.has_rt=1; R.rt.n=1; R.rt.color[0]=&linear;
    cs->sh[5]->rf.nb=1; cs->sh[5]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_UBOP,.reg=0};
    S.ubo[5][0]=(p_bind_buf){.addr=(uint64_t)mem,.size=4}; nr=0; int depth=0;
    CHECK("compute uniform read cannot precede aliased attachment write",!csh_cs(cs->sh[5],&d,ranges,&nr,&depth));
    cs->sh[5]->rf.b[0].kind=NVN_RB_SBUFP;
    S.ssbo[5][0]=S.ubo[5][0]; nr=0;
    CHECK("compute storage access cannot precede aliased attachment write",!csh_cs(cs->sh[5],&d,ranges,&nr,&depth));
    tex_t overlapping=linear; overlapping.serial++; overlapping.mem=(uint8_t *)mem+64; overlapping.L.size=128;
    mtl_reg_tex(504,&overlapping,NULL); S.tex[5][0]=504;
    cs->sh[5]->rf.b[0].kind=NVN_RB_TEX; nr=0;
    CHECK("offset compute texture read cannot precede overlapping target",!csh_cs(cs->sh[5],&d,ranges,&nr,&depth));
    S.tex[1][0]=504; drawpr->sh[1]->rf.b[0].kind=NVN_RB_TEX;
    CHECK("offset sampled storage splits merged pass",draw_samples_rt(drawpr));
    // Read-only compute SSBOs and size-0 storage bindings (pool-span fallback via csh_sbuf_len)
    {
        reset();
        R.has_rt=1; R.rt.n=1; R.rt.color[0]=&t;   // t is non-aliased (mem == NULL)
        NvProg *sp=[NvProg new]; sp->sh[1]=[NvShader new]; sp->sh[1]->stage=1; sp->sh[1]->rf.nb=1;
        sp->sh[1]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=0};   // draw reads [mem+64, mem+128)
        S.ssbo[1][0]=(p_bind_buf){.addr=(uint64_t)mem+64,.size=64};
        csh_rng rd[CSH_RN], wr[CSH_RN]; int nrd=0, nwr=0, dpth=0;
        CHECK("draw read-only SSBO listed",csh_draw_reads(sp,&dw,NULL,rd,&nrd) && nrd==1);
        // 1. Compute read-only SSBO overlapping earlier draw read does not add to write ranges (no false hazard)
        cs->sh[5]->rf.nb=1; cs->sh[5]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.rw=0,.reg=0}; cs->sh[5]->sb_ro=0;
        S.ssbo[5][0]=(p_bind_buf){.addr=(uint64_t)mem+64,.size=64};
        nwr=0; CHECK("read-only compute SSBO (rw=0) adds no write range",csh_cs(cs->sh[5],&d,wr,&nwr,&dpth) && nwr==0 && !csh_hit(wr,nwr,rd,nrd));
        cs->sh[5]->rf.b[0].rw=1; cs->sh[5]->sb_ro=1u;
        nwr=0; CHECK("read-only compute SSBO (sb_ro) adds no write range",csh_cs(cs->sh[5],&d,wr,&nwr,&dpth) && nwr==0 && !csh_hit(wr,nwr,rd,nrd));
        cs->sh[5]->sb_ro=0;
        nwr=0; CHECK("writable compute SSBO still conflicts with draw read",csh_cs(cs->sh[5],&d,wr,&nwr,&dpth) && nwr==1 && csh_hit(wr,nwr,rd,nrd));
        // 2. Size-0 writable compute SSBO resolves to [addr, pool_end): disjoint from earlier draw read passes, overlapping fails
        S.ssbo[5][0]=(p_bind_buf){.addr=(uint64_t)mem+256,.size=0};
        nwr=0; CHECK("size-0 writable compute SSBO past draw read resolves to pool tail and does not hit",csh_cs(cs->sh[5],&d,wr,&nwr,&dpth) && nwr==1 && wr[0].lo==(uint64_t)mem+256 && wr[0].hi==(uint64_t)mem+getpagesize() && !csh_hit(wr,nwr,rd,nrd));
        S.ssbo[5][0]=(p_bind_buf){.addr=(uint64_t)mem+32,.size=0};
        nwr=0; CHECK("size-0 writable compute SSBO before draw read overlaps draw read",csh_cs(cs->sh[5],&d,wr,&nwr,&dpth) && nwr==1 && csh_hit(wr,nwr,rd,nrd));
        // 3. Size-0 read-only compute SSBO overlapping earlier draw read adds no write range, but still refuses aliased attachment
        cs->sh[5]->rf.b[0].rw=0;
        nwr=0; CHECK("size-0 read-only compute SSBO adds no write range",csh_cs(cs->sh[5],&d,wr,&nwr,&dpth) && nwr==0);
        R.rt.color[0]=&linear;   // linear covers [mem, mem+256)
        nwr=0; CHECK("size-0 read-only compute SSBO overlapping attachment is refused",!csh_cs(cs->sh[5],&d,wr,&nwr,&dpth));
        R.rt.color[0]=&t;
        // 4. Size-0 compute SSBO outside any memory pool is refused
        S.ssbo[5][0]=(p_bind_buf){.addr=(uint64_t)mem+getpagesize()+64,.size=0};
        cs->sh[5]->rf.b[0].rw=1;
        nwr=0; CHECK("size-0 compute SSBO outside any pool is refused",!csh_cs(cs->sh[5],&d,wr,&nwr,&dpth));
        // 5. End-to-end cs_hoist_try with size-0 output in a disjoint pool region vs overlapping
        if(cshoist_on()) {
            cs->sh[5]->rf.nb=1; cs->sh[5]->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.rw=1,.reg=0,.aid=0};
            S.cprog=&cp; S.ds.dw=0; S.ds.st=0;
            chain znext={0}; emit(&znext,OP_DISPATCH,&d,sizeof d); emit(&znext,OP_END,NULL,0);
            S.ssbo[5][0]=(p_bind_buf){.addr=(uint64_t)mem+256,.size=0};
            g_csh_n=0; before=g_csh_moved;
            mtl_sub_begin(); g_exec_next=znext.p; cs_hoist_try(sp,&dw,NULL); mtl_sub_commit(); mtl_drain();
            CHECK("size-0 output dispatch hoists when pool tail is disjoint from draw reads",g_csh_moved==before+1 && g_csh_n==1 && csh_take(g_csh_op[0]) && !g_csh_n);
            S.ssbo[5][0]=(p_bind_buf){.addr=(uint64_t)mem+32,.size=0};
            g_csh_n=0; before=g_csh_moved;
            mtl_sub_begin(); g_exec_next=znext.p; cs_hoist_try(sp,&dw,NULL); mtl_sub_commit(); mtl_drain();
            CHECK("size-0 output dispatch stays when pool tail overlaps draw reads",g_csh_moved==before && !g_csh_n);
            g_exec_next=NULL;
        }
    }
    mtl_pool_del(mem); free(mem);
}
static void feedback_without_signal(void) { post_complete(1, 0, 0); }
static void cond_complete_fence1(void) { atomic_store_explicit(&g_done, 1, memory_order_release); }
static void wait_budgets(void) {
    id<MTLSharedEvent> saved_event = g_ev;
    uint64_t saved_done = g_done, saved_fence = g_fence;
    post_rec saved_post = g_postr[1];
    uint64_t saved_n[WS_N], saved_blk[WS_N], saved_ns[WS_N];
    for (int i = 0; i < WS_N; i++) { saved_n[i] = g_ws_n[i]; saved_blk[i] = g_ws_blk[i]; saved_ns[i] = g_ws_ns[i]; }
    unsigned char saved_fend[sizeof g_fend]; memcpy(saved_fend, g_fend, sizeof g_fend);
    uint64_t saved_wake_n = g_ws_wake_n, saved_wake_ns = g_ws_wake_ns, saved_fb_ns = g_ws_fb_ns;
    memset(&g_fend[1], 0, sizeof g_fend[1]); g_ws_wake_n = 0;
    int fast = fast_wake();
    g_ev = (id<MTLSharedEvent>)[WaitBudgetEvent new]; g_done = 0; g_fence = 1;
    test_budget_active = 1;
    const uint64_t hour = 3600000000000ull;
    const struct {
        const char *name;
        uint64_t timeout, elapsed, event_ms, remaining;
        int fallback;
    } cases[] = {
        {"20 ms exhausted", 20000000, 20000000, 20, 0, 0},
        {"20.5 ms retains 500 us", 20500000, 20000000, 20, 500000, 1},
        {"early event failure retains full budget", 20000000, 0, 20, 20000000, 1},
        {"event overshoots deadline", 20000000, 21000000, 20, 0, 0},
        {"zero timeout", 0, 0, 0, 0, 0},
        {"sub-ms timeout", 999999, 0, 0, 0, 0},
        {"one ms exhausted", 1000000, 1000000, 1, 0, 0},
        {"infinite sentinel keeps one hour per stage", UINT64_MAX, hour, 3600000, hour, 1},
        {"finite hour plus 20 ms retains 20 ms", hour + 20000000, hour, 3600000, 20000000, 1},
        {"finite two hours keeps fallback hour clamp", 2 * hour + 20000000, hour, 3600000, hour, 1},
    };
    int sites[] = {WS_SYNC, WS_SYNC_NEWEST, WS_ACQ};
    for (unsigned si = 0; si < sizeof sites / sizeof *sites; si++) {
        for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
            const typeof(*cases) *c = &cases[i];
            uint64_t ws_before = g_ws_n[sites[si]];
            test_budget = (typeof(test_budget)){.now = 1999750000, .event_elapsed = c->elapsed};
            printf("budget: %s, site=%d, fast=%d, ledger=%d\n", c->name, sites[si], fast, ws_on());
            CHECK("incomplete fence returns false", !mtl_wait_at(1, c->timeout, sites[si]));
            CHECK("wait ledger counts the call once", !ws_on() || g_ws_n[sites[si]] - ws_before == 1);
            CHECK("event receives truncated and clamped milliseconds", test_budget.event_calls == fast
                && (!fast || (test_budget.event_ms == c->event_ms && test_budget.event_fence == 1)));
            CHECK("only the virtual event advances time", test_budget.now == 1999750000 + (fast ? c->elapsed : 0));
            int fallback = fast ? c->fallback : 1;
            uint64_t remaining = fast ? c->remaining : (c->timeout > hour ? hour : c->timeout);
            // An unbounded wait first waits to the 10 s mark, where it reports a hang (mtl_wait_at, "[RED] the host has waited 10 s"), then on to its deadline
            int hang_mark = fallback && c->timeout == UINT64_MAX;
            CHECK("feedback wait count", test_budget.cond_calls == fallback + hang_mark);
            CHECK("an unbounded wait reports a hang at 10 s first", !hang_mark || test_budget.cond_first == 10000000000ll);
            CHECK("feedback absolute deadline has only remaining budget", !fallback
                || test_budget.cond_remaining == (int64_t)remaining);
        }
    }
    test_budget = (typeof(test_budget)){.now = 1999750000}; g_done = 1;
    CHECK("completed fence returns immediately", mtl_wait_at(1, 20000000, WS_ACQ));
    CHECK("completed fence skips both waits", !test_budget.event_calls && !test_budget.cond_calls
        && test_budget.now == 1999750000);
    g_done = 0;
    CHECK("public zero-time poll returns false", !mtl_wait(1, 0));
    CHECK("public zero-time poll skips event and has zero deadline", !test_budget.event_calls
        && test_budget.cond_calls == 1 && test_budget.cond_remaining == 0);
    CHECK("timed-out and polled waits leave wake stamp clear", atomic_load(&g_fend[1].wfence) == 0);
    if (fast) {
        volatile uint32_t event = 0;
        g_postr[1] = (post_rec){.fence = 1, .n = 1, .ops = calloc(1, sizeof(post_op))};
        g_postr[1].ops[0] = (post_op){.kind = 1, .val = &event, .v = 47};
        test_budget = (typeof(test_budget)){.now = 1999750000, .event_elapsed = 7000000, .event_success = 1};
        CHECK("signaled event succeeds through real post_early", mtl_wait_at(1, 20000000, WS_ACQ));
        CHECK("CPU event is visible before successful return", event == 47 && g_done == 1
            && g_postr[1].claimed && !g_postr[1].ops);
        CHECK("successful early wait skips feedback wait", test_budget.event_calls == 1 && !test_budget.cond_calls);
        g_ev = (id<MTLSharedEvent>)[WaitBudgetEvent new];
        g_done = 0; event = 0;
        g_postr[1] = (post_rec){.fence = 1, .n = 1, .ops = calloc(1, sizeof(post_op))};
        g_postr[1].ops[0] = (post_op){.kind = 1, .val = &event, .v = 53};
        test_budget = (typeof(test_budget)){.now = 1999750000, .event_elapsed = hour};
        test_event_completion = feedback_without_signal;
        CHECK("feedback raises the shared event and wakes an infinite wait at once", mtl_wait_at(1, UINT64_MAX, WS_ACQ));
        CHECK("unsignaled feedback wake publishes CPU effects without timing out or falling back",
            event == 53 && g_done == 1 && g_ev.signaledValue == 1 && g_postr[1].claimed && !g_postr[1].ops
            && test_budget.event_calls == 1 && !test_budget.cond_calls && test_budget.now == 1999750000);
        test_event_completion = NULL;
        CHECK("acquire waits leave wake stamp clear", atomic_load(&g_fend[1].wfence) == 0);
        // Fast-wake accounting: sub-ms poll and non-newest sites stay clear; positive-budget newest-fence stamps.
        const struct { uint64_t timeout; int site; } skip_fast[] = {
            {999999, WS_SYNC_NEWEST}, {20000000, WS_SYNC}, {20000000, WS_READTEX},
        };
        for (unsigned i = 0; i < sizeof skip_fast / sizeof *skip_fast; i++) {
            g_ev = (id<MTLSharedEvent>)[WaitBudgetEvent new]; g_done = 0;
            test_budget = (typeof(test_budget)){.now = 1999750000, .event_success = 1};
            CHECK("fast non-counted wait succeeds", mtl_wait_at(1, skip_fast[i].timeout, skip_fast[i].site));
        }
        CHECK("sub-ms poll and non-newest fast waits leave wake stamp clear", atomic_load(&g_fend[1].wfence) == 0);
        g_ev = (id<MTLSharedEvent>)[WaitBudgetEvent new]; g_done = 0;
        test_budget = (typeof(test_budget)){.now = 1999750000, .event_success = 1};
        CHECK("newest-fence fast wait succeeds", mtl_wait_at(1, 20000000, WS_SYNC_NEWEST));
    } else {
        // Fallback-path accounting: zero timeout and non-newest sites stay clear; positive-budget newest-fence stamps.
        test_cond_completion = cond_complete_fence1;
        const struct { uint64_t timeout; int site; } skip_fb[] = {
            {0, WS_SYNC_NEWEST}, {20000000, WS_SYNC}, {20000000, WS_ACQ},
        };
        for (unsigned i = 0; i < sizeof skip_fb / sizeof *skip_fb; i++) {
            g_done = 0; test_budget = (typeof(test_budget)){.now = 1999750000};
            CHECK("fallback non-counted wait succeeds", mtl_wait_at(1, skip_fb[i].timeout, skip_fb[i].site));
        }
        CHECK("zero-timeout and non-newest fallback waits leave wake stamp clear", atomic_load(&g_fend[1].wfence) == 0);
        g_done = 0; test_budget = (typeof(test_budget)){.now = 1999750000};
        CHECK("newest-fence fallback wait with sub-ms budget succeeds", mtl_wait_at(1, 999999, WS_SYNC_NEWEST));
        test_cond_completion = NULL;
    }
    CHECK("successful newest-fence wait stamps wake only when ledger is on",
        atomic_load(&g_fend[1].wfence) == (uint64_t)ws_on());
    if (ws_on()) ws_fb(1, CACurrentMediaTime() - 0.001);
    CHECK("paired feedback records one wake sample", g_ws_wake_n == (uint64_t)ws_on());
    test_budget_active = 0; memset(&test_budget, 0, sizeof test_budget);
    g_ev = saved_event; g_done = saved_done; g_fence = saved_fence; g_postr[1] = saved_post;
    for (int i = 0; i < WS_N; i++) { g_ws_n[i] = saved_n[i]; g_ws_blk[i] = saved_blk[i]; g_ws_ns[i] = saved_ns[i]; }
    memcpy(g_fend, saved_fend, sizeof g_fend);
    g_ws_wake_n = saved_wake_n; g_ws_wake_ns = saved_wake_ns; g_ws_fb_ns = saved_fb_ns;
}
static dispatch_semaphore_t waiter_started, waiter_done;
static void *early_waiter(void *arg) {
    dispatch_semaphore_signal(waiter_started); post_early((uintptr_t)arg); dispatch_semaphore_signal(waiter_done); return NULL;
}
static void posts(void) {
    // Pause the real completion owner between claim and its first event write.
    uint64_t f=g_fence+1; post_rec *r=&g_postr[f%POST_RING]; volatile uint32_t event=0;
    r->ops=calloc(1,sizeof *r->ops); r->ops[0]=(post_op){.kind=1,.val=&event,.v=47}; r->n=1; r->fence=f; r->claimed=0;
    CHECK("completion owner claimed",post_claim(r,f));
    waiter_started=dispatch_semaphore_create(0); waiter_done=dispatch_semaphore_create(0);
    pthread_t th; pthread_create(&th,NULL,early_waiter,(void *)(uintptr_t)f);
    dispatch_semaphore_wait(waiter_started,DISPATCH_TIME_FOREVER);
    int returned=dispatch_semaphore_wait(waiter_done,dispatch_time(DISPATCH_TIME_NOW,50000000))==0;
    CHECK("competing waiter waits for CPU effects",!returned);
    CHECK("fence remains incomplete while owner is paused",g_done<f);
    post_run(r,0,0); if(!returned) dispatch_semaphore_wait(waiter_done,DISPATCH_TIME_FOREVER); pthread_join(th,NULL);
    CHECK("event visible before successful wait",event==47 && g_done>=f);
    // A late callback must not touch the new generation of its old ring slot.
    r->fence=f+POST_RING; r->claimed=0; r->n=1;
    r->ops=calloc(1,sizeof *r->ops); r->ops[0]=(post_op){.kind=1,.val=&event,.mode=1,.v=3};
    int stale=post_claim(r,f);
    CHECK("old fence cannot claim recycled slot",!stale);
    if(stale) post_run(r,0,0);
    post_complete(f,0,0);
    CHECK("old callback leaves future event untouched",event==47);
    free(r->ops); r->ops=NULL; r->n=0; r->claimed=1;

    post_rec *a=&g_postr[(f+1)%POST_RING], *b=&g_postr[(f+2)%POST_RING];
    *a=(post_rec){.fence=f+1,.n=1,.ops=calloc(1,sizeof(post_op))};
    *b=(post_rec){.fence=f+2,.n=1,.ops=calloc(1,sizeof(post_op))};
    a->ops[0]=(post_op){.kind=1,.val=&event,.v=10};
    b->ops[0]=(post_op){.kind=1,.val=&event,.mode=1,.v=5};
    post_complete(f+2,0,0);
    CHECK("later completion applies earlier events in order",event==15 && g_done==f+2);
    post_complete(f+1,0,0); post_complete(f+2,0,0);
    CHECK("callbacks never repeat an event",event==15);

    // post_early (DM_NVN_FAST_WAKE) advances g_done without advancing g_fb_done / WS_ALLOC;
    // real commit feedback (post_complete) advances g_fb_done and unlocks WS_ALLOC.
    uint64_t f3=f+3; post_rec *c=&g_postr[f3%POST_RING];
    *c=(post_rec){.fence=f3,.n=1,.ops=calloc(1,sizeof(post_op))};
    c->ops[0]=(post_op){.kind=1,.val=&event,.v=21};
    post_early(f3);
    CHECK("post_early advances g_done without unlocking WS_ALLOC / g_fb_done",
          event==21 && g_done==f3 && atomic_load(&g_fb_done)==f+2 && !wait_done(f3,WS_ALLOC));
    post_complete(f3,0,0);
    CHECK("real feedback advances g_fb_done and unlocks WS_ALLOC without repeating event",
          event==21 && atomic_load(&g_fb_done)==f3 && wait_done(f3,WS_ALLOC));
}
int main(int argc, char **argv) { @autoreleasepool {
    if(argc==2 && !strcmp(argv[1],"--cpu")) {
        alarm(10); setbuf(stdout,NULL); wait_budgets(); posts();
        printf("CPU completion: %d checks, %d failed\n",checks,failed); return failed!=0;
    }
    alarm(30); setbuf(stdout,NULL); mtl_init();
    NSError *error=nil;
    id<MTLLibrary> lib=[g_dev newLibraryWithSource:[NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "constant uint dm_sb_fits [[function_constant(%u)]];\n"
        "constant uint dm_sb_fits_mask = is_function_constant_defined(dm_sb_fits) ? dm_sb_fits : 0u;\n"
        "vertex float4 v(uint i [[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[i],0,1); }\n"
        "fragment float4 red() { return float4(1,0,0,1); }\n"
        "struct Two { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; };\n"
        "fragment Two two() { return {float4(1,0,0,1),float4(0,1,0,1)}; }\n"
        "struct Six { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; float4 c2 [[color(2)]]; float4 c3 [[color(3)]]; float4 c4 [[color(4)]]; float4 c5 [[color(5)]]; };\n"
        "fragment Six six() { Six o; o.c0=float4(0,1,1,1); o.c1=float4(0.2,0.8,1,1); o.c2=float4(0.4,0.6,1,1); o.c3=float4(0.6,0.4,1,1); o.c4=float4(0.8,0.2,1,1); o.c5=float4(1,0,1,1); return o; }\n"
        "struct ReadArgs { texture2d<float> t [[id(0)]]; };\n"
        "fragment Six six_read(constant ReadArgs &a [[buffer(0)]]) { float4 c=a.t.read(uint2(0)); return {c,c,c,c,c,c}; }\n"
        "struct UboArgs { constant uint *u [[id(0)]]; };\n"
        "fragment float4 layer_color(constant UboArgs &a [[buffer(0)]]) { return float4(a.u[35]&255u)/255.0; }\n"
        "fragment Six six_ubo(constant UboArgs &a [[buffer(0)]]) { uint v=*a.u; float4 c=float4(v&255u,(v>>8)&255u,(v>>16)&255u,(v>>24)&255u)/255.0; return {c,c,c,c,c,c}; }\n"
        "struct SbLen { uint4 _m0[1]; };\n"
        "struct SbUboArgs { constant uint *u [[id(0)]]; constant SbLen *c27 [[id(1)]]; };\n"
        "fragment Six six_sb(constant SbUboArgs &a [[buffer(0)]]) { uint v = (((dm_sb_fits_mask & 1u) != 0u) || (0u + (*a.c27)._m0[0].x) < (*a.c27)._m0[0].y) ? *a.u : 0u; float4 c=float4(v&255u,(v>>8)&255u,(v>>16)&255u,(v>>24)&255u)/255.0; return {c,c,c,c,c,c}; }\n"
        "struct Args { device uint *p [[id(0)]]; };\n"
        "kernel void compute_one(constant Args &a [[buffer(0)]]) { *a.p=73; }\n"
        "struct TfCap { uint4 offset, args; device const uint *order; uint first, count, base_instance, pad; ulong reserved; };\n"
        "vertex void v_tf(uint i [[vertex_id]], constant TfCap &c [[buffer(14)]], device uint *dst [[buffer(8)]]) { uint l=i-c.first; if(l<c.args.x) dst[c.offset.x/4+l]=73; }\n"
        "struct CopyArgs { device const uint *src [[id(0)]]; device uint *dst [[id(1)]]; };\n"
        "kernel void compute_copy(constant CopyArgs &a [[buffer(0)]]) { *a.dst=*a.src; }\n", (unsigned)DMSH_SB_FITS_FC] options:nil error:&error];
    if(!lib) { fprintf(stderr,"%s\n",error.localizedDescription.UTF8String); return 2; }
    slices(lib); slice_copies(lib); slices_mrt(lib); level_group(lib); faces(lib); faces_sb_fits(lib); merges(lib); merge_read_order(lib); merges_cpu_visible(lib); hoists(lib); posts();
    printf("performance ordering: %d checks, %d failed\n",checks,failed); return failed!=0;
} }
