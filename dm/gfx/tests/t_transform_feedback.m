// Production feedback replay, append/resume, overflow and GPU-count gathering.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, fails;
#define CHECK(c,label) do { checks++; if(!(c)){fails++;fprintf(stderr,"FAIL: %s\n",label);} }while(0)
static void finish(void) { CHECK(mtl_wait(mtl_sub_commit(),5000000000ull),"submission completes");CHECK(!mtl_last_commit_error(),"no GPU error"); }
static NvShader *shader(NSString *path) {
    NSError *e=nil;NSString *src=[NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:&e];
    id<MTLLibrary> lib=[g_dev newLibraryWithSource:src options:nil error:&e];
    if(!lib){fprintf(stderr,"%s\n",e.localizedDescription.UTF8String);abort();}
    NvShader *vs=[NvShader new];vs->fn=[lib newFunctionWithName:@"main0"];vs->tf_fn=[lib newFunctionWithName:@"main0_tf"];vs->tf_stride[0]=20;
    return vs;
}
static void state(int what,void *control) {p_tf_state s={.what=what,.ctl=(uint64_t)control};state_op(OP_TF_STATE,&s);tf_state_gpu(&s);}
// Vertex stream 0 and an input of vs that reads it (none for NULL), set as recorded binds set them: a deferred update counts only in a stream the shader's inputs read, and the replay
// keeps notes about both until they are set again
static void stream(NvShader *vs,const void *mem,uint64_t size) {
    va_st a={.fmt=NVN_FORMAT_R32F};p_bind_vattr va={.n=mem!=NULL};memcpy(va.st,&a,sizeof a);
    vs->rf.nv=va.n;state_op(OP_BIND_VATTR,&va);state_vbuf_range(0,(NVNbufferRange){(uint64_t)mem,size});
}
static void bind(void *output,size_t size) {p_tf_bind b={.index=0,.addr=(uint64_t)output,.size=size};state_op(OP_TF_BIND,&b);}
static void record(const float *p,unsigned n) {const float want[5]={n,n+10,n+40,n+50,n+60};CHECK(!memcmp(p,want,sizeof want),"interleaved captured values and order");}
static uint8_t *commands;static size_t used;
static void emit(unsigned op,const void *p,size_t n) {size_t z=(8+n+7)&~7ull;op_hdr h={op,(uint32_t)z};memcpy(commands+used,&h,8);if(n)memcpy(commands+used+8,p,n);used+=z;}
int main(int argc,char **argv) { @autoreleasepool {
    if(argc!=2){fprintf(stderr,"pass the fixture made by test_transform_feedback.py --fixture\n");return 2;}
    mtl_init();state_reset();memset(&R,0,sizeof R);
    void *memory=NULL;if(posix_memalign(&memory,getpagesize(),65536))abort();memset(memory,0,65536);mtl_pool_add(memory,65536);
    float *output=(float *)memory;uint32_t *ctl=(uint32_t *)((uint8_t *)memory+4096),*ctl2=ctl+16,*ctl3=ctl+32;
    NvProg *pr=[NvProg new];pr->sh[0]=shader(@(argv[1]));
    p_draw dw={.prim=0,.first=2,.count=3,.instances=1};S.rast_discard=1;
    mtl_sub_begin();bind(output,100);state(0,ctl);tf_draw(pr,&dw,NULL);state(2,ctl);finish();
    CHECK(ctl[0]==60&&ctl[4]==3&&ctl[5]==1,"pause saves byte offsets and draw count");
    for(unsigned i=0;i<3;i++)record(output+5*i,i+2);
    mtl_sub_begin();state(3,ctl);dw.first=9;tf_draw(pr,&dw,NULL);state(1,ctl2);finish();
    CHECK(ctl2[0]==100&&ctl2[4]==5,"resume appends only the vertices that fit");
    record(output+15,9);record(output+20,10);CHECK(output[25]==0,"overflow leaves the next record untouched");
    // Source count is zero on the CPU until an earlier GPU copy supplies five.
    // Whole-triangle truncation accepts three, in packed-index order.
    uint32_t *indices=(uint32_t *)((uint8_t *)memory+8192),*args=indices+32,*source=args+16;
    const uint32_t order[5]={6,2,4,1,5};memcpy(indices,order,sizeof order);source[0]=5;
    NvShader *reader=shader([@(argv[1]) stringByAppendingString:@".geo"]);
    NSError *error=nil;id<MTLLibrary> drawlib=[g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nstruct A{device uint* p[[id(0)]];};\nvertex float4 v(uint n[[vertex_id]],constant A&a[[buffer(0)]]){return float4(0,0,0,1);}\nvertex void vd(uint n[[vertex_id]],constant A&a[[buffer(0)]]){a.p[n]=0x800+n;}\n" options:nil error:&error];
    CHECK(drawlib!=nil,"indirect-count consumer compiles");
    NvShader *consumer=[NvShader new];consumer->fn=[drawlib newFunctionWithName:@"v"];consumer->discard_fn=[drawlib newFunctionWithName:@"vd"];
    consumer->ae=[consumer->discard_fn newArgumentEncoderWithBufferIndex:0];consumer->rf.nb=1;consumer->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.rw=1,.reg=0,.aid=0};
    NvProg *drawpr=[NvProg new];drawpr->sh[0]=consumer;static prog_t pg={.serial=910601};serial_put(pg.serial,drawpr);
    tex_t target={.magic=MAGIC('T','E','X',0),.serial=910602};target.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D,.format=NVN_FORMAT_RGBA8,.width=8,.height=8,.depth=1,.levels=1,.samples=1};
    memset(output,0,256);mtl_sub_begin();bind(output,100);state(0,ctl3);
    void *mb;uint64_t off,gpu;mtl_gpu_addr((uint64_t)args,4,&mb,&off,&gpu);
    void *sb;uint64_t so,sg;mtl_gpu_addr((uint64_t)source,4,&sb,&so,&sg);
    enc_b_copy_buffer(blit(),(__bridge id<MTLBuffer>)sb,so,(__bridge id<MTLBuffer>)mb,off,4);
    void *ib;uint64_t io,ig;mtl_gpu_addr((uint64_t)indices,sizeof order,&ib,&io,&ig);
    tf_geometry(reader,ig,gpu,3,0);state(1,ctl3);
    // Consume the saved count in the same submission, without a CPU readback.
    commands=(uint8_t *)memory+32768;uint32_t *written=(uint32_t *)((uint8_t *)memory+16384);
    p_set_rt rt={.n=1};rt.color[0]=&target;emit(OP_SET_RT,&rt,sizeof rt);
    p_bind_program bp={.prog=&pg,.stages=1};emit(OP_BIND_PROGRAM,&bp,sizeof bp);
    p_bind_buf ssbo={.stage=0,.index=0,.addr=(uint64_t)written,.size=64};emit(OP_BIND_SSBO,&ssbo,sizeof ssbo);
    p_rast_discard rd={.on=1};emit(OP_RAST_DISCARD,&rd,sizeof rd);
    p_draw draw={.prim=0,.instances=1,.ind=(uint64_t)ctl3+16};emit(OP_DRAW,&draw,sizeof draw);emit(OP_END,NULL,0);
    mtl_exec(commands);finish();
    CHECK(ctl3[0]==60&&ctl3[4]==3,"geometry uses the GPU count and keeps complete primitives");
    record(output,6);record(output+5,2);record(output+10,4);CHECK(output[15]==0,"incomplete final primitive is not captured");
    CHECK(written[0]==0x800&&written[1]==0x801&&written[2]==0x802&&written[3]==0,"saved GPU count controls the following draw");
    // The earlier single-output, three-stream skinning layout retains its
    // independent byte strides and offsets with the GPU counter implementation.
    pr->sh[0]=shader([@(argv[1]) stringByAppendingString:@".split"]);
    pr->sh[0]->tf_stride[0]=12;pr->sh[0]->tf_stride[1]=pr->sh[0]->tf_stride[2]=4;
    float *second=output+128,*third=output+160;memset(output,0,1024);
    mtl_sub_begin();bind(output,36);
    p_tf_bind b1={.index=1,.addr=(uint64_t)second,.size=12},b2={.index=2,.addr=(uint64_t)third,.size=12};state_op(OP_TF_BIND,&b1);state_op(OP_TF_BIND,&b2);
    state(0,ctl);dw.first=4;dw.count=3;tf_draw(pr,&dw,NULL);state(1,ctl);finish();
    CHECK(ctl[0]==36&&ctl[1]==12&&ctl[2]==12&&ctl[4]==3,"three streams advance by their own byte strides");
    const float position[9]={4,14,24,5,15,25,6,16,26},packed[3]={44,45,46};
    CHECK(!memcmp(output,position,sizeof position),"separate position stream");
    CHECK(!memcmp(second,packed,sizeof packed)&&!memcmp(third,packed,sizeof packed),"separate packed streams");
    // Tropical Freeze records feedback with rasterization enabled and no colour
    // writes. Exercise the command replay branch as well as the capture helper.
    state_reset();memset(&R,0,sizeof R);memset(&S.chmask,0,sizeof S.chmask);
    pr->sh[0]=shader(@(argv[1]));static prog_t tfpg={.serial=910603};serial_put(tfpg.serial,pr);
    memset(output,0,256);used=0;mtl_sub_begin();emit(OP_SET_RT,&rt,sizeof rt);
    bp.prog=&tfpg;emit(OP_BIND_PROGRAM,&bp,sizeof bp);
    p_tf_bind capture={.index=0,.addr=(uint64_t)output,.size=100};emit(OP_TF_BIND,&capture,sizeof capture);
    p_tf_state begin={.what=0,.ctl=(uint64_t)ctl},end={.what=1,.ctl=(uint64_t)ctl};
    emit(OP_TF_STATE,&begin,sizeof begin);dw.first=1;dw.count=3;emit(OP_DRAW,&dw,sizeof dw);
    emit(OP_TF_STATE,&end,sizeof end);emit(OP_END,NULL,0);mtl_exec(commands);finish();
    CHECK(ctl[0]==60&&ctl[4]==3,"rasterized draw records feedback through command replay");
    for(unsigned i=0;i<3;i++)record(output+5*i,i+1);
    // Scarlet and Violet's skinning: a begin, one array capture and an end with no control buffer per mesh. With the state known on the CPU the captures need no tf_prepare
    // and share one pass; one that reads or writes what an earlier one of the pass wrote waits behind a barrier inside the pass. DM_NVN_TF_CPU=0 (the test's second run): the
    // same bytes, a pass each
    state_reset();memset(&R,0,sizeof R);S.rast_discard=1;memset(output,0,2048);   // the interleaved shader of the replay above (a new one could take a freed shader's address, and its pipeline)
    float *o1=output+256,*o2=output+288,*o3=output+320,*o4=output+352;uint64_t t0[4],t1[4],t2[4],t3[4];int on=tf_cpu_on();
    mtl_sub_begin();mtl_tf_stats(t0);dw.count=3;dw.instances=1;
    bind(o1,60);state(0,NULL);dw.first=2;tf_draw(pr,&dw,NULL);state(1,NULL);
    bind(o2,60);state(0,NULL);dw.first=5;tf_draw(pr,&dw,NULL);state(1,NULL);
    bind(o3,60);state(0,NULL);dw.first=8;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_tf_stats(t1);
    CHECK(on?t1[0]-t0[0]==3&&t1[1]==t0[1]&&t1[2]-t0[2]==1&&g_tf_enc!=nil:t1[0]==t0[0]&&t1[1]-t0[1]==3&&t1[2]-t0[2]==3&&!g_tf_enc,"three sessions into separate ranges: no tf_prepare and one pass with the state on the CPU");
    stream(pr->sh[0],o1,60);   // a vertex stream that is the first capture's output
    bind(o4,60);state(0,NULL);dw.first=11;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_tf_stats(t2);CHECK(on?t2[2]==t1[2]&&t2[3]-t1[3]==1:t2[2]-t1[2]==1&&t2[3]==t1[3],"a capture that reads what a capture of the open pass wrote waits behind a barrier in the pass");
    stream(pr->sh[0],NULL,0);
    bind(o2,60);state(0,NULL);dw.first=20;tf_draw(pr,&dw,NULL);state(1,NULL);   // written before the barrier: joins
    bind(o4,60);state(0,NULL);dw.first=30;tf_draw(pr,&dw,NULL);state(1,NULL);   // written after it: another barrier, so the later capture's bytes stay
    mtl_tf_stats(t3);CHECK(on?t3[2]==t2[2]&&t3[3]-t2[3]==1:t3[2]-t2[2]==2,"a capture into a range written since the pass's last barrier waits behind another, one into a range written before it joins");
    finish();
    for(unsigned i=0;i<3;i++){record(o1+5*i,i+2);record(o2+5*i,i+20);record(o3+5*i,i+8);record(o4+5*i,i+30);}
    CHECK(!g_tf_enc,"the capture pass ends with its command buffer");
    // Scarlet ends each capture with a control buffer: the saves wait for the pass's end, and a capture that reads one ends the pass
    uint32_t *c4=ctl+48,*c5=ctl+64,*c6=ctl+80;memset(c4,0,3*64);
    mtl_sub_begin();mtl_tf_stats(t0);dw.count=3;
    bind(o1,60);state(0,NULL);dw.first=40;tf_draw(pr,&dw,NULL);state(1,c4);
    bind(o2,60);state(0,NULL);dw.first=50;dw.count=2;tf_draw(pr,&dw,NULL);state(1,c5);dw.count=3;
    mtl_tf_stats(t1);CHECK(on?t1[2]-t0[2]==1&&g_tf_enc!=nil&&g_tf_nsave==2:t1[2]-t0[2]==2,"ends with control buffers leave the capture pass open, their saves waiting");
    stream(pr->sh[0],c5,32);   // a vertex stream that is a saved state
    bind(o3,60);state(0,NULL);dw.first=60;tf_draw(pr,&dw,NULL);state(2,c6);
    mtl_tf_stats(t2);CHECK(t2[2]-t1[2]==1,"a capture that reads a control buffer saved in the open pass starts another pass, after the saves");
    stream(pr->sh[0],NULL,0);finish();
    CHECK(c4[0]==60&&c4[4]==3&&c4[5]==1&&c5[0]==40&&c5[4]==2&&c6[0]==60&&c6[4]==3,"each control buffer holds its own capture's offsets and count");
    for(unsigned i=0;i<3;i++){record(o1+5*i,i+40);record(o3+5*i,i+60);}record(o2,50);record(o2+5,51);
    mtl_sub_begin();bind(o1,100);state(0,NULL);dw.first=2;dw.count=3;tf_draw(pr,&dw,NULL);dw.first=7;dw.count=4;tf_draw(pr,&dw,NULL);state(1,ctl3);finish();
    CHECK(ctl3[0]==100&&ctl3[4]==5&&ctl3[5]==1,"an end with a control buffer saves the state the CPU kept: offsets, the count clipped to the buffer");
    record(o1+15,7);record(o1+20,8);
    // An inline update made while the capture pass is open is deferred: a capture that reads it or writes over it starts another pass, after the update has landed
    uint8_t *upd=(uint8_t *)memory+12288,bytes[64];memset(bytes,0x5a,sizeof bytes);memset(upd,0,64);
    mtl_sub_begin();mtl_tf_stats(t0);dw.count=3;
    bind(o1,60);state(0,NULL);dw.first=70;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_sub_update(bytes,(uint64_t)upd,64);
    bind(o2,60);state(0,NULL);dw.first=80;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_tf_stats(t1);CHECK(on?t1[2]-t0[2]==1&&g_nubd==1:t1[2]-t0[2]==2,"an inline update that no capture reads leaves the capture pass open");
    stream(pr->sh[0],upd,64);   // a vertex stream the update wrote
    bind(o3,60);state(0,NULL);dw.first=90;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_tf_stats(t2);CHECK(t2[2]-t1[2]==1&&!g_nubd,"a capture that reads an inline update deferred in the open pass starts another pass, after the update");
    stream(pr->sh[0],NULL,0);
    mtl_sub_update(bytes,(uint64_t)o4,60);
    bind(o4,60);state(0,NULL);dw.first=100;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_tf_stats(t3);CHECK(t3[2]-t2[2]==1,"a capture into a range an inline update deferred in the open pass wrote starts another pass");
    finish();
    for(unsigned i=0;i<3;i++){record(o1+5*i,i+70);record(o2+5*i,i+80);record(o3+5*i,i+90);record(o4+5*i,i+100);}
    CHECK(upd[0]==0x5a&&upd[63]==0x5a,"the inline update landed");
    // A capture into what an earlier capture of the pass read (a vertex stream) waits for it too
    float *o5=output+384;
    mtl_sub_begin();mtl_tf_stats(t0);dw.count=3;
    stream(pr->sh[0],o5,60);
    bind(o1,60);state(0,NULL);dw.first=110;tf_draw(pr,&dw,NULL);state(1,NULL);
    stream(pr->sh[0],NULL,0);
    bind(o2,60);state(0,NULL);dw.first=120;tf_draw(pr,&dw,NULL);state(1,NULL);   // reads nothing of the first, writes elsewhere: joins
    mtl_tf_stats(t1);CHECK(on?t1[2]-t0[2]==1&&t1[3]==t0[3]:t1[2]-t0[2]==2,"captures into separate ranges with separate reads share the pass with no barrier");
    bind(o5,60);state(0,NULL);dw.first=130;tf_draw(pr,&dw,NULL);state(1,NULL);
    mtl_tf_stats(t2);CHECK(on?t2[2]==t1[2]&&t2[3]-t1[3]==1:t2[2]-t1[2]==1,"a capture into a range an earlier capture of the pass reads waits behind a barrier in the pass");
    finish();
    for(unsigned i=0;i<3;i++){record(o1+5*i,i+110);record(o2+5*i,i+120);record(o5+5*i,i+130);}
    // A capture whose vertex stage writes memory or reads it through a binding with no range here (a texture, global memory, a storage buffer named by a uniform buffer)
    NvShader *w=[NvShader new];w->rf.nb=1;
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_CBUF,.reg=2};CHECK(!tf_vs_wild(w),"a uniform buffer slot is a range the capture pass knows");
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SAMP};CHECK(!tf_vs_wild(w),"a sampler reads no memory");
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=1};CHECK(!tf_vs_wild(w),"a storage buffer slot read is a range the capture pass knows");
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=1,.rw=1};CHECK(tf_vs_wild(w),"a storage buffer write");
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_TEX};CHECK(tf_vs_wild(w),"a texture read");
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_GMEM};CHECK(tf_vs_wild(w),"a global memory read");
    w->rf.b[0]=(nvn_rbind){.kind=NVN_RB_SBUFU};CHECK(tf_vs_wild(w),"a storage buffer whose address is in a uniform buffer");
    if(on){nvn_tf_job jj={0};tf_rng mm[52];int nr0;
        mtl_sub_begin();bind(o1,60);state(0,NULL);dw.first=140;tf_draw(pr,&dw,NULL);state(1,NULL);
        bind(o2,60);state(0,NULL);int nm0=tf_ranges(&jj,mm,&nr0);
        CHECK(tf_order(pr,&dw,&jj,0,mm,nm0,nr0)==0&&tf_order(pr,&dw,&jj,1,mm,nm0,nr0)==1,"a capture that may touch anything waits for the earlier captures of the pass");
        g_tf_wild=1;CHECK(tf_order(pr,&dw,&jj,0,mm,nm0,nr0)==1,"and every later capture waits for it");g_tf_wild=0;
        state(1,NULL);finish();record(o1,140);}
    // A game barrier that orders primitives between two captures: the second waits behind a barrier in the pass
    state_reset();memset(&R,0,sizeof R);memset(o1,0,60);memset(o2,0,60);used=0;
    mtl_sub_begin();mtl_tf_stats(t0);
    p_rast_discard rdon={.on=1};emit(OP_RAST_DISCARD,&rdon,sizeof rdon);bp.prog=&tfpg;emit(OP_BIND_PROGRAM,&bp,sizeof bp);
    p_tf_state b0={.what=0},e0={.what=1};p_draw d3={.prim=0,.first=150,.count=3,.instances=1};
    capture.addr=(uint64_t)o1;capture.size=60;emit(OP_TF_BIND,&capture,sizeof capture);emit(OP_TF_STATE,&b0,sizeof b0);emit(OP_DRAW,&d3,sizeof d3);emit(OP_TF_STATE,&e0,sizeof e0);
    int32_t order_bits=NVN_BARRIER_ORDER_PRIMITIVES_BIT;emit(OP_BARRIER,&order_bits,4);
    capture.addr=(uint64_t)o2;emit(OP_TF_BIND,&capture,sizeof capture);emit(OP_TF_STATE,&b0,sizeof b0);d3.first=160;emit(OP_DRAW,&d3,sizeof d3);emit(OP_TF_STATE,&e0,sizeof e0);
    emit(OP_END,NULL,0);mtl_exec(commands);mtl_tf_stats(t1);finish();
    CHECK(on?t1[2]-t0[2]==1&&t1[3]-t0[3]==1:t1[2]-t0[2]==2,"a capture after a game barrier that orders primitives waits behind a barrier in the pass");
    for(unsigned i=0;i<3;i++){record(o1+5*i,i+150);record(o2+5*i,i+160);}
    // A texture first used by a transform feedback capture while a GPU copy into its storage is pending in the same command buffer:
    // encode_args waits for the copy (gpu_read_wait), ending the open capture pass (g_tf_enc); tf_draw must open a new pass and bind again.
    {
        uint8_t *tmem = NULL; if (posix_memalign((void **)&tmem, getpagesize(), 256 << 10)) abort();
        memset(tmem, 0, 256 << 10); mtl_pool_add(tmem, 256 << 10);
        pool_t tpool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = tmem, .size = 256 << 10};
        static const uint8_t red[8] = {0x00, 0xf8, 0x00, 0xf8}, green[8] = {0xe0, 0x07, 0xe0, 0x07};
        memcpy(tmem + 0x10000, green, 8);
        tex_t tx[2];
        for (int i = 0; i < 2; i++) {
            memset(&tx[i], 0, sizeof tx[i]);
            tx[i].magic = MAGIC('T','E','X',0); tx[i].serial = nvn_new_serial(); tx[i].pool = &tpool;
            tx[i].off = (uint64_t)(0x20000 + i * 0x10000); tx[i].mem = tmem + tx[i].off;
            tx[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .width = 4, .height = 4, .depth = 1, .levels = 1, .samples = 1, .format = NVN_FORMAT_RGB_DXT1};
            nvn_tex_layout(&tx[i].d, &tx[i].L); tx[i].has_layout = 1;
            memcpy(tx[i].mem, red, 8); mtl_tex_init(&tx[i]); mtl_reg_tex(211 + i, &tx[i], NULL);
        }
        id<MTLLibrary> tlib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nstruct A{texture2d<float> t[[id(0)]];};\nvertex float4 v0(uint n[[vertex_id]]){return float4(0,0,0,1);}\nvertex void vtf(uint n[[vertex_id]],constant A&a[[buffer(0)]],device float*o[[buffer(8)]]){o[n]=a.t.read(uint2(0,0)).g;}\n" options:nil error:&error];
        CHECK(tlib != nil, "tf pending-copy shader compiles");
        NvShader *tvs = [NvShader new]; tvs->fn = [tlib newFunctionWithName:@"v0"]; tvs->tf_fn = [tlib newFunctionWithName:@"vtf"];
        tvs->ae = [tvs->tf_fn newArgumentEncoderWithBufferIndex:0]; tvs->arg_len = tvs->ae.encodedLength;
        tvs->rf.abi = 0; tvs->rf.nb = 1; tvs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 0, .aid = 0};
        tvs->tf_stride[0] = 4;
        NvProg *tpr = [NvProg new]; tpr->sh[0] = tvs;
        float *to0 = (float *)(tmem + 0x4000), *to1 = (float *)(tmem + 0x4100);
        state_reset(); memset(&R, 0, sizeof R); S.rast_discard = 1;
        mtl_sub_begin(); mtl_tf_stats(t0);
        sub_copy((uint64_t)(uintptr_t)(tmem + 0x10000), (uint64_t)(uintptr_t)tx[1].mem, 8, 1);
        p_bind_tex1 bt0 = {.stage = 0, .slot = 0, .h = 211}, bt1 = {.stage = 0, .slot = 0, .h = 212};
        p_draw td = {.prim = 0, .first = 0, .count = 1, .instances = 1};
        state_op(OP_BIND_TEX1, &bt0); bind(to0, 16); state(0, NULL); tf_draw(tpr, &td, NULL); state(1, NULL);
        state_op(OP_BIND_TEX1, &bt1); bind(to1, 16); state(0, NULL); tf_draw(tpr, &td, NULL); state(1, NULL);
        mtl_tf_stats(t1);
        CHECK(t1[2] - t0[2] == (uint64_t)(on ? 2 : 3), "tf pending copy: binding ended g_tf_enc and tf_draw opened a new pass");
        finish();
        CHECK(to0[0] == 0.0f && to1[0] == 1.0f, "tf pending copy: both captures read expected texels after re-opening g_tf_enc");
        for (int i = 0; i < 2; i++) { mtl_reg_tex(211 + i, NULL, NULL); mtl_tex_release(&tx[i]); }
        mtl_alias_drop_pool(&tpool); mtl_pool_del(tmem); mtl_drain(); free(tmem);
    }
    printf("feedback: %d checks, %d failed\n",checks,fails);return fails!=0;
} }
