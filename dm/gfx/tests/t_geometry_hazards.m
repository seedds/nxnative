// Actual GPU dependency: GS writes a counter, next vertex capture reads it.
// Rebinding that memory as a uniform must retain the same ordering.
#define main geometry_fixture_main
#include "t_geometry.m"
#undef main
// Independent scalar oracle: a job may join a run only when no pair of its
// ranges and an earlier job's ranges overlaps with at least one of them a write.
static __attribute__((noinline)) int access_reference(const geo_access *a,const geo_access *b) {
    if(a->unknown_write||b->unknown_write)return 1;
    if(a->unknown_read&&b->writes)return 1;
    if(b->unknown_read&&a->writes)return 1;
    for(int i=0;i<a->n;i++)for(int j=0;j<b->n;j++)
        if((a->r[i].write||b->r[j].write)&&a->r[i].lo<b->r[j].hi&&b->r[j].lo<a->r[i].hi)return 1;
    return 0;
}
static int run_reference(const geo_access *jobs,int n,const geo_access *b) {for(int i=0;i<n;i++)if(access_reference(&jobs[i],b))return 1;return 0;}
static geo_run_access run_u;
static int run_candidate(const geo_access *jobs,int n,const geo_access *b) {
    run_u.w.n=run_u.r.n=run_u.unknown_read=run_u.unknown_write=0;for(int i=0;i<n;i++)geo_run_note(&run_u,&jobs[i]);return geo_run_conflict(&run_u,b);
}
static uint32_t access_random(uint32_t *s){*s^=*s<<13;*s^=*s>>17;*s^=*s<<5;return *s;}
static void access_contract(void) {
    uint32_t seed=0x91b73e42;int mismatches=0,conflicts=0;static geo_access jobs[GEO_RUN];
    for(int trial=0;trial<4096;trial++) {
        int n=1+access_random(&seed)%(trial&1?4:GEO_RUN-1);memset(jobs,0,sizeof jobs);
        for(int side=0;side<=n;side++) {
            unsigned k=access_random(&seed)%(trial%5==0?66:12);
            for(unsigned q=0;q<k;q++) {
                // dense addresses make touching, nested and partly overlapping ranges common
                uint64_t lo=0x1000+(access_random(&seed)%(trial&2?4096:512))*32ull;
                if((trial&7)==1&&side==n)lo+=1ull<<32;
                int write=(trial&7)==0?0:(access_random(&seed)%(trial&4?64:8))==0;
                geo_access_add(&jobs[side],lo,1+access_random(&seed)%256,write);
            }
        }
        if(trial%29==0)geo_access_add(&jobs[access_random(&seed)%(n+1)],UINT64_MAX-3,8,1);
        if(trial%31==0)geo_access_add(&jobs[n],0x1000,0,0);
        int c=run_candidate(jobs,n,&jobs[n]);conflicts+=c;
        mismatches+=c!=run_reference(jobs,n,&jobs[n]);
    }
    EXPECT("4096 runs agree with scalar dependency oracle",0,mismatches);
    EXPECT("random runs cover both outcomes",1,conflicts>200&&conflicts<3900);
    geo_access a={0},b={0};for(int i=0;i<64;i++)geo_access_add(&a,0x1000+i*64,32,0);
    EXPECT("64 read ranges do not conflict",0,run_candidate(&a,1,&a));
    geo_access_add(&b,0x1000+63*64+32,32,1);
    EXPECT("adjacent half-open ranges stay independent",0,run_candidate(&a,1,&b));
    EXPECT("adjacent write before reads stays independent",0,run_candidate(&b,1,&a));
    b=(geo_access){0};geo_access_add(&b,0x1000+63*64+31,32,1);
    EXPECT("one-byte overlap with range 63 is detected",1,run_candidate(&a,1,&b));
    geo_access_add(&a,0x1000+63*64,32,1);
    EXPECT("duplicate range promoted to write sets bit 63",1ull<<63,a.writes);
    b=(geo_access){0};geo_access_add(&b,0x1000+63*64,1,0);
    EXPECT("promoted write conflicts with later read",1,run_candidate(&a,1,&b));
    geo_access w[2]={0};geo_access_add(&w[0],0x2000,16,1);geo_access_add(&w[1],0x2010,16,1);b=(geo_access){0};geo_access_add(&b,0x200f,2,0);
    EXPECT("read across two merged writes is detected",1,run_candidate(w,2,&b));
    b=(geo_access){0};geo_access_add(&b,0x2020,16,0);
    EXPECT("read just past merged writes stays independent",0,run_candidate(w,2,&b));
    geo_access_add(&a,0x100000,1,0);
    EXPECT("read-range overflow conflicts with write",1,run_candidate(&a,1,&(geo_access){.r={{0x2000,0x2010,1}},.writes=1,.n=1}));
    EXPECT("read-range overflow stays independent of read-only draw",0,run_candidate(&a,1,&(geo_access){.r={{0x2000,0x2010,0}},.n=1}));
    EXPECT("earlier writes conflict with later read-range overflow",1,run_candidate(w,2,&a));
    // Read-only SBUFU / IMG / TBUF / drv_read[0] set unknown_read (not unknown_write) and hoist together;
    // writable/atomic SBUFU / IMG / GMEM set unknown_write and still split.
    {
        NvProg *rp=[NvProg new]; NvShader *fs=[NvShader new], *gs=[NvShader new];
        nvn_rbind fb[2]={{.kind=NVN_RB_SBUFU,.reg=0,.rw=0},{.kind=NVN_RB_TBUF,.reg=1,.rw=0}};
        nvn_rbind gb[1]={{.kind=NVN_RB_SBUFU,.reg=0,.rw=0}};
        fs->rf.b=fb; fs->rf.nb=2; fs->rf.drv_read[0]=1; gs->rf.b=gb; gs->rf.nb=1;
        rp->sh[1]=fs;
        geo_access ro=geo_access_of(rp,gs);
        EXPECT("read-only SBUFU/TBUF/drv0 sets unknown_read only",1,ro.unknown_read&&!ro.unknown_write);
        EXPECT("consecutive read-only SBUFU draws hoist without conflict",0,run_candidate(&ro,1,&ro));
        EXPECT("read-only SBUFU draw still conflicts with known write",1,run_candidate(w,2,&ro));
        EXPECT("known write still conflicts with earlier read-only SBUFU draw",1,run_candidate(&ro,1,&w[0]));
        gb[0].rw=1;
        geo_access rw=geo_access_of(rp,gs);
        EXPECT("writable SBUFU sets unknown_write",1,rw.unknown_write);
        EXPECT("writable SBUFU conflicts with read-only draw",1,run_candidate(&ro,1,&rw));
        gb[0]=(nvn_rbind){.kind=NVN_RB_GMEM,.rw=1};
        geo_access gm=geo_access_of(rp,gs);
        EXPECT("writable GMEM sets unknown_write",1,gm.unknown_write);
        fs->rf.b=NULL; fs->rf.nb=0; gs->rf.b=NULL; gs->rf.nb=0;
    }
}
// After a drain in this submission, a CPU read waits only for writes encoded after it (drw_valid)
static void drain_contract(void) {
    pend_reset(); g_sub_serial = 41; g_drain_sub = ~0ull;
    sbw_note(0x10000, 64, SBW_GPU);
    EXPECT("no drain: a write earlier in the submission is a hazard",1,geo_cpu_hazard(0x10000,4));
    drw_drained();
    EXPECT("drained: an earlier write no longer counts",0,geo_cpu_hazard(0x10000,4));
    EXPECT("the drain re-encodes bindings",1,args_changed(0)&&args_changed(2));
    sbw_note(0x20000, 16, SBW_GPU);
    EXPECT("a storage write after the drain counts",1,geo_cpu_hazard(0x2000c,4));
    EXPECT("only where it wrote",0,geo_cpu_hazard(0x20010,4));
    pend_add(0x30000, 8, 2);
    EXPECT("a copy after the drain counts",1,geo_cpu_hazard(0x30004,4));
    g_wr_epoch++; g_wr_tracked++;
    EXPECT("a geometry kernel's epoch keeps the list",1,drw_valid());
    g_wr_epoch++;
    EXPECT("another epoch bump (feedback) drops it",0,drw_valid());
    EXPECT("then the submission-wide sets answer",1,geo_cpu_hazard(0x10000,4));
    drw_drained(); sbw_note(0x40000, 0, SBW_GPU);
    EXPECT("a write of unknown size drops the list",0,drw_valid());
    drw_drained(); for (int i = 0; i <= DRW_N; i++) sbw_note(0x1000000 + (uint64_t)i * 0x2000, 16, SBW_GPU);
    EXPECT("an overflowing list drops it",0,drw_valid());
    drw_drained(); for (int i = 0; i < 4 * DRW_N; i++) sbw_note(0x1000000 + (uint64_t)i * 16, 16, SBW_GPU);
    EXPECT("adjacent writes merge instead of overflowing",1,drw_valid()&&g_ndrw==1);
    g_sub_serial++;
    EXPECT("a new submission has no drain",0,drw_valid());
    pend_reset();
}
static int access_benchmark(void) {
    // the shape of Donkey Kong Bananza's runs: shared reads, one private write each, no conflict
    static geo_access jobs[GEO_RUN];for(int i=0;i<GEO_RUN;i++) {
        for(int j=0;j<32;j++)geo_access_add(&jobs[i],0x1000+j*64,32,0);
        geo_access_add(&jobs[i],0x100000+i*4096,32,1);
    }
    volatile unsigned sink=0;
    for(int trial=0;trial<12;trial++) {
        double times[2];for(int turn=0;turn<2;turn++) {
            int mode=(trial&1)?1-turn:turn;
            uint64_t t=bp_now();unsigned sum=0;
            for(int k=0;k<200;k++) {   // one whole run, each job checked against the jobs before it
                if(mode){run_u.w.n=run_u.r.n=run_u.unknown_read=run_u.unknown_write=0;geo_run_note(&run_u,&jobs[0]);for(int i=1;i<GEO_RUN;i++){sum+=geo_run_conflict(&run_u,&jobs[i]);geo_run_note(&run_u,&jobs[i]);}}
                else for(int i=1;i<GEO_RUN;i++)sum+=run_reference(jobs,i,&jobs[i]);
            }
            times[mode]=(bp_now()-t)/1e6;sink+=sum;
        }
        printf("ACCESS_BENCH %d reference_ms %.6f candidate_ms %.6f\n",trial,times[0],times[1]);
    }
    return sink!=0;
}
// A stream bound with size 0 reads no guest memory, wherever it points: it is in no list of what a draw reads
static void empty_stream_contract(void) {
    NvProg *pr=[NvProg new];state_reset();
    S.vbuf[3]=(NVNbufferRange){1,0};S.vbuf[4]=(NVNbufferRange){0x1000,0};
    geo_access a=geo_access_of(pr,nil);
    EXPECT("empty streams are no unknown access",0,a.unknown_read||a.unknown_write);EXPECT("empty streams add no range",0,a.n);
    static csh_rng r[CSH_RN];int n=0;p_draw d={.count=1,.instances=1};
    EXPECT("a draw with empty streams can move compute past it",1,csh_draw_reads(pr,&d,NULL,r,&n));EXPECT("its list holds no empty stream",0,n);
    S.vbuf[5]=(NVNbufferRange){0x2000,64};a=geo_access_of(pr,nil);n=0;
    EXPECT("a stream with data stays a known range",1,a.n==1&&!a.unknown_read&&!a.unknown_write);
    EXPECT("a stream with data stays listed",1,csh_draw_reads(pr,&d,NULL,r,&n)&&n==1);
    state_reset();
}
enum { DEP_STORAGE, DEP_UNIFORM, RUN_EMPTY_STREAM, NORUN_UNALIGNED_STREAM };
static void dependency(int mode) {
    int uniform=mode==DEP_UNIFORM,independent=mode>=RUN_EMPTY_STREAM;   // independent: the two draws touch different memory
    id<MTLLibrary> l=library(@"#include <metal_stdlib>\nusing namespace metal;\n"
      "struct B{device uint*p[[id(0)]];};struct C{device float*dst;uint4 info;};\n"
      "vertex float4 unused(constant B&b[[buffer(0)]]){return float4(float(b.p[0]),0,0,1);}\n"
      "vertex void capture(uint v[[vertex_id]],constant B&b[[buffer(0)]],constant C&c[[buffer(13)]]){c.dst[0]=float(b.p[0]);}\n"
      "struct G{device float*in[[id(0)]];device float4*out[[id(1)]];device uint*ix[[id(2)]];constant uint4*info[[id(3)]];device uint*map[[id(4)]];device uint*p[[id(5)]];};\n"
      "kernel void geometry(constant G&g[[buffer(0)]],uint3 t[[thread_position_in_grid]]){if(t.x||t.y||t.z)return;float x=g.in[0]*.8-.8;g.p[0]=uint(g.in[0])+1;g.out[0]=float4(x,-.5,0,1);g.out[1]=float4(x+.6,-.5,0,1);g.out[2]=float4(x,.5,0,1);g.ix[0]=0;g.ix[1]=1;g.ix[2]=2;g.ix[3]=0xffffffffu;}\n"
      "struct V{device float4*p[[id(0)]];};vertex float4 reader(uint v[[vertex_id]],constant V&a[[buffer(0)]]){return a.p[v];}\nfragment float4 red(){return float4(1,0,0,1);}\n");
    int helpers[]={0,1,2,3,4},rh[]={1};NvProg *pr=[NvProg new];
    pr->sh[0]=shader(l,@"unused",0,NULL,0);NvShader *vs=pr->sh[0];vs->geo_fn=[l newFunctionWithName:@"capture"];
    vs->rf.nb=1;vs->rf.b[0]=(nvn_rbind){.kind=uniform?NVN_RB_CBUF:NVN_RB_SBUFP,.reg=0,.aid=0};
    vs->ae=[vs->geo_fn newArgumentEncoderWithBufferIndex:0];vs->arg_len=vs->ae.encodedLength;
    pr->sh[1]=shader(l,@"red",1,NULL,0);pr->sh[2]=shader(l,@"geometry",2,helpers,5);NvShader *gs=pr->sh[2];
    gs->rf.b[gs->rf.nb++]=(nvn_rbind){.kind=NVN_RB_SBUFP,.reg=0,.aid=5,.rw=1};gs->ae=[gs->fn newArgumentEncoderWithBufferIndex:0];gs->arg_len=gs->ae.encodedLength;
    strcpy(gs->key,"fedcba9876543210_b");gs->geo_vertices=3;gs->geo_invocations=1;gs->geo_output=7;gs->geo_stride=4;gs->geo_index_stride=4;
    g_shcache=[NSMutableDictionary dictionary];g_shcache[@"fedcba9876543210_bg0"]=gs;g_shcache[@"fedcba9876543210_bgv"]=shader(l,@"reader",0,rh,1);
    prog_t cp={.serial=9700+mode};serial_put(cp.serial,pr);
    uint8_t *cmd;posix_memalign((void**)&cmd,getpagesize(),65536);memset(cmd,0,65536);mtl_pool_add(cmd,65536);size_t used=0;
    #define EMIT(OP,X) do{size_t z=(8+sizeof(X)+7)&~7ull;op_hdr h={OP,(uint32_t)z};memcpy(cmd+used,&h,8);memcpy(cmd+used+8,&(X),sizeof(X));used+=z;}while(0)
    tex_t target={.magic=MAGIC('T','E','X',0),.serial=9800+mode,.d={.target=NVN_TEXTURE_TARGET_2D,.format=NVN_FORMAT_RGBA8,.width=32,.height=32,.depth=1,.levels=1,.samples=1}};
    p_set_rt rt={.n=1};rt.color[0]=&target;EMIT(OP_SET_RT,rt);p_viewports vp={.n=1};vp.v[0][2]=vp.v[0][3]=32;EMIT(OP_VIEWPORTS,vp);
    p_clear_color cl={.mask=15,.rgba={0,0,0,1}};EMIT(OP_CLEAR_COLOR,cl);p_bind_program bp={&cp,7};EMIT(OP_BIND_PROGRAM,bp);
    p_bind_buf bind={.stage=0,.index=0,.addr=(uint64_t)(cmd+32768),.size=4};if(uniform){EMIT(OP_BIND_UBO,bind);}else{EMIT(OP_BIND_SSBO,bind);}bind.stage=2;EMIT(OP_BIND_SSBO,bind);
    if(independent){p_bind_vbuf vb={.first=3,.n=1};vb.r[0]=mode==RUN_EMPTY_STREAM?(NVNbufferRange){1,0}:(NVNbufferRange){(uint64_t)(cmd+24577),16};EMIT(OP_BIND_VBUF,vb);}
    p_draw d={.prim=0,.count=1,.instances=1};EMIT(OP_DRAW,d);
    if(independent){bind.stage=0;bind.addr+=16;EMIT(OP_BIND_SSBO,bind);bind.stage=2;EMIT(OP_BIND_SSBO,bind);}
    EMIT(OP_DRAW,d);op_hdr end={OP_END,8};memcpy(cmd+used,&end,8);
    #undef EMIT
    state_reset();memset(&R,0,sizeof R);mtl_set_frame(100+mode);mtl_sub_begin();uint64_t cuts=g_cuts;mtl_exec(cmd);
    id<MTLBuffer> rb=[g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];EXPECT("readback buffer",1,rb!=nil);if(!rb)abort();[blit() copyFromTexture:tex_mtl(&target) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(32,32,1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:128 destinationBytesPerImage:4096];finish();
    uint8_t *px=rb.contents;
    if(independent) {
        EXPECT("first draw wrote its own storage",1,*(uint32_t*)(cmd+32768));EXPECT("second draw wrote its own storage",1,*(uint32_t*)(cmd+32768+16));
        EXPECT("the draws cover their position",1,px[(14*32+5)*4]>200);
        EXPECT(mode==RUN_EMPTY_STREAM?"an empty stream at an unaligned address does not keep draws out of a run":"a stream with data at an unaligned address stays out of a run",mode==RUN_EMPTY_STREAM?2:1,g_geo_nrun);
    } else {
        EXPECT("next capture sees earlier GS write",2,*(uint32_t*)(cmd+32768));
        EXPECT("first draw covers original position",1,px[(14*32+5)*4]>200);EXPECT("dependent draw covers updated position",1,px[(14*32+18)*4]>200);
        EXPECT("dependent geometry does not join earlier run",1,g_geo_nrun);
        EXPECT("geometry boundary submits early only when enabled",cut_draws()==1,g_cuts>cuts);
    }
    mtl_tex_release(&target);mtl_pool_del(cmd);mtl_drain();free(cmd);
}
// GPU-side geometry setup (nvn_geometry.inc geo_draw_gpu): indirect arrays, zero counts,
// GPU-written direct indexed (u8/u16/u32), indirect indexed, overflow fallback, and escape hatch.
enum { GGPU_IND_ARRAYS, GGPU_IND_ZERO, GGPU_IDX_U8, GGPU_IDX_U16, GGPU_IDX_U32, GGPU_IDX_IND, GGPU_OVERFLOW, GGPU_OFF };
static void gpu_setup_case(int mode) {
    id<MTLLibrary> l = library(@"#include <metal_stdlib>\nusing namespace metal;\n"
      "struct W{device uint*ind[[id(0)]];device uchar*ib[[id(1)]];};\n"
      "kernel void write_ind(constant W&w[[buffer(0)]],uint t[[thread_position_in_grid]]){\n"
      " if(t)return;\n"
      " uint m=w.ind[15];\n"
      " if(m==0u||m==7u){w.ind[0]=2u;w.ind[1]=2u;w.ind[2]=1u;w.ind[3]=3u;}\n"
      " else if(m==1u){w.ind[0]=0u;w.ind[1]=2u;w.ind[2]=0u;w.ind[3]=0u;w.ind[4]=2u;w.ind[5]=0u;w.ind[6]=0u;w.ind[7]=0u;}\n"
      " else if(m==2u){w.ib[0]=5u;w.ib[1]=7u;}\n"
      " else if(m==3u){device ushort*p=reinterpret_cast<device ushort*>(w.ib);p[0]=5u;p[1]=7u;}\n"
      " else if(m==4u){device uint*p=reinterpret_cast<device uint*>(w.ib);p[0]=5u;p[1]=7u;}\n"
      " else if(m==5u){device ushort*p=reinterpret_cast<device ushort*>(w.ib);p[0]=99u;p[1]=5u;p[2]=7u;w.ind[0]=2u;w.ind[1]=2u;w.ind[2]=1u;w.ind[3]=as_type<uint>(-2);w.ind[4]=1u;}\n"
      " else if(m==6u){w.ind[0]=5000000u;w.ind[1]=1u;w.ind[2]=0u;w.ind[3]=0u;w.ind[4]=1u;w.ind[5]=1u;w.ind[6]=2u;w.ind[7]=4u;}\n"
      "}\n"
      "struct C{device uint*dst;uint4 info;uint stride;short slot[144];};\n"
      "vertex float4 unused(){return float4(0,0,0,1);}\n"
      "vertex void capture(uint v[[vertex_id]],uint i[[instance_id]],constant C&c[[buffer(13)]]){\n"
      " uint4 ci=c.info; if(v-ci.x>=ci.y||i-ci.z>=ci.w)return;\n"
      " device uint*p=c.dst+(ulong(i-ci.z)*ci.y+v-ci.x)*c.stride;\n"
      " p[0]=as_type<uint>(float(v)); p[1]=as_type<uint>(float(i)); p[2]=0u; p[3]=0x3f800000u;\n"
      "}\n"
      "struct G{device uint*in[[id(0)]];device float4*out[[id(1)]];device uint*ix[[id(2)]];constant uint4*info[[id(3)]];device uint*map[[id(4)]];device atomic_uint*cnt[[id(5)]];};\n"
      "kernel void geometry(constant G&g[[buffer(0)]],uint3 tid[[thread_position_in_grid]]){\n"
      " uint np=g.info[1].x, span=g.info[0].x, icnt=g.info[0].y;\n"
      " if(tid.x>=np||tid.y>=icnt||tid.z>=1u)return;\n"
      " uint idx=g.map[tid.x];\n"
      " device uint*rec=g.in+(ulong(tid.y)*span+idx)*144u;\n"
      " float fv=as_type<float>(rec[0]), fi=as_type<float>(rec[1]);\n"
      " atomic_fetch_add_explicit(&g.cnt[0],1u,memory_order_relaxed);\n"
      " uint grp=tid.y*np+tid.x; uint vb=grp*3u, ib=grp*4u;\n"
      " float cx=-0.875f+fv*0.25f, cy=-0.875f+fi*0.25f;\n"
      " g.out[vb+0]=float4(cx-0.08f,cy-0.08f,0,1); g.out[vb+1]=float4(cx+0.08f,cy-0.08f,0,1); g.out[vb+2]=float4(cx,cy+0.08f,0,1);\n"
      " g.ix[ib+0]=vb+0; g.ix[ib+1]=vb+1; g.ix[ib+2]=vb+2; g.ix[ib+3]=0xffffffffu;\n"
      "}\n"
      "struct V{device float4*p[[id(0)]];};struct ROut{float4 pos[[position]];};vertex ROut reader(uint v[[vertex_id]],constant V&a[[buffer(0)]]){return {a.p[v]};}\n"
      "fragment float4 red(){return float4(1,0,0,1);}\n");
    int wh[] = {0, 1}, gh[] = {0, 1, 2, 3, 4}, rh[] = {1};
    NvProg *cpr = [NvProg new];
    cpr->sh[5] = shader(l, @"write_ind", 5, NULL, 0);
    NvShader *cs = cpr->sh[5];
    cs->rf.tg[0] = 1; cs->rf.tg[1] = 1; cs->rf.tg[2] = 1;
    cs->rf.nb = 2;
    cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 0, .rw = 1};
    cs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 1, .aid = 1, .rw = 1};
    cs->ae = [cs->fn newArgumentEncoderWithBufferIndex:0]; cs->arg_len = cs->ae.encodedLength;
    (void)wh;

    NvProg *pr = [NvProg new];
    pr->sh[0] = shader(l, @"unused", 0, NULL, 0);
    pr->sh[0]->geo_fn = [l newFunctionWithName:@"capture"];
    pr->sh[1] = shader(l, @"red", 1, NULL, 0);
    pr->sh[2] = shader(l, @"geometry", 2, gh, 5);
    NvShader *gs = pr->sh[2];
    gs->rf.b[gs->rf.nb++] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 5, .rw = 1};
    gs->ae = [gs->fn newArgumentEncoderWithBufferIndex:0]; gs->arg_len = gs->ae.encodedLength;
    snprintf(gs->key, sizeof gs->key, "11223344556677%02x", mode);
    gs->geo_vertices = 3; gs->geo_invocations = 1; gs->geo_output = 7; gs->geo_stride = 4; gs->geo_index_stride = 4;
    g_shcache = [NSMutableDictionary dictionary];
    g_shcache[[NSString stringWithFormat:@"%.16s_bg0", gs->key]] = gs;
    g_shcache[[NSString stringWithFormat:@"%.16s_bgv", gs->key]] = shader(l, @"reader", 0, rh, 1);

    prog_t cprog = {.serial = 9850 + mode * 2}, gprog = {.serial = 9851 + mode * 2};
    serial_put(cprog.serial, cpr); serial_put(gprog.serial, pr);
    uint8_t *cmd; posix_memalign((void **)&cmd, getpagesize(), 65536); memset(cmd, 0, 65536); mtl_pool_add(cmd, 65536);
    uint32_t *ind_mem = (uint32_t *)(cmd + 32768);
    uint8_t *ib_mem = cmd + 36864;
    uint32_t *cnt_mem = (uint32_t *)(cmd + 40960);
    ind_mem[15] = (uint32_t)mode;
    size_t used = 0;
    #define EMIT(OP, X) do { size_t z = (8 + sizeof(X) + 7) & ~7ull; op_hdr h = {OP, (uint32_t)z}; memcpy(cmd + used, &h, 8); memcpy(cmd + used + 8, &(X), sizeof(X)); used += z; } while (0)
    tex_t target = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 9900 + mode, .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1}};
    p_set_rt rt = {.n = 1}; rt.color[0] = &target; EMIT(OP_SET_RT, rt);
    p_viewports vp = {.n = 1}; vp.v[0][2] = vp.v[0][3] = 64; EMIT(OP_VIEWPORTS, vp);
    p_clear_color cl = {.mask = 15, .rgba = {0, 0, 0, 1}}; EMIT(OP_CLEAR_COLOR, cl);
    p_bind_program bcp = {&cprog, 0x20}; EMIT(OP_BIND_PROGRAM, bcp);
    p_bind_buf bs0 = {.stage = 5, .index = 0, .addr = (uint64_t)ind_mem, .size = 64}; EMIT(OP_BIND_SSBO, bs0);
    p_bind_buf bs1 = {.stage = 5, .index = 1, .addr = (uint64_t)ib_mem, .size = 64}; EMIT(OP_BIND_SSBO, bs1);
    p_dispatch dp = {.x = 1, .y = 1, .z = 1}; EMIT(OP_DISPATCH, dp);
    p_bind_program bgp = {&gprog, 7}; EMIT(OP_BIND_PROGRAM, bgp);
    p_bind_buf bgs = {.stage = 2, .index = 0, .addr = (uint64_t)cnt_mem, .size = 16}; EMIT(OP_BIND_SSBO, bgs);
    if (mode == GGPU_IND_ARRAYS || mode == GGPU_OFF) {
        p_draw d = {.prim = 0, .ind = (uint64_t)ind_mem}; EMIT(OP_DRAW, d);
    } else if (mode == GGPU_IND_ZERO) {
        p_draw d0 = {.prim = 0, .ind = (uint64_t)ind_mem}; EMIT(OP_DRAW, d0);
        p_draw d1 = {.prim = 0, .ind = (uint64_t)(ind_mem + 4)}; EMIT(OP_DRAW, d1);
    } else if (mode == GGPU_IDX_U8 || mode == GGPU_IDX_U16 || mode == GGPU_IDX_U32) {
        int it = mode == GGPU_IDX_U8 ? 0 : mode == GGPU_IDX_U16 ? 1 : 2;
        p_draw_idx di = {.prim = 0, .itype = it, .count = 2, .instances = 2, .base_vertex = -2, .base_instance = 1, .ibuf = (uint64_t)ib_mem};
        EMIT(OP_DRAW_IDX, di);
    } else if (mode == GGPU_IDX_IND) {
        p_draw_idx di = {.prim = 0, .itype = 1, .ibuf = (uint64_t)ib_mem, .ind = (uint64_t)ind_mem};
        EMIT(OP_DRAW_IDX, di);
    } else if (mode == GGPU_OVERFLOW) {
        p_draw d0 = {.prim = 0, .ind = (uint64_t)ind_mem}; EMIT(OP_DRAW, d0);
    }
    op_hdr end = {OP_END, 8}; memcpy(cmd + used, &end, 8);
    #undef EMIT

    if (g_geo_gpu_stat) memset(g_geo_gpu_stat.contents, 0, 16);
    g_geo_gpu_on = mode == GGPU_OFF ? 0 : 1;
    uint64_t w0 = g_mdi_waits;
    state_reset(); memset(&R, 0, sizeof R); mtl_set_frame(200 + mode); mtl_sub_begin(); mtl_exec(cmd);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:64 * 64 * 4 options:MTLResourceStorageModeShared];
    if (!rb) { EXPECT("readback buffer allocated", 1, 0); g_geo_gpu_on = 1; mtl_tex_release(&target); mtl_pool_del(cmd); mtl_drain(); free(cmd); return; }
    res_add(rb);
    [blit() copyFromTexture:tex_mtl(&target) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(64, 64, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:64 * 4 destinationBytesPerImage:64 * 64 * 4];
    finish();
    const uint8_t *px = rb.contents;
    int (^px_red)(int, int) = ^(int vx, int iy) {
        int x = vx * 8 + 4, y = (7 - iy) * 8 + 4;
        return px[(y * 64 + x) * 4] > 200;
    };
    const uint32_t *st = g_geo_gpu_stat ? (const uint32_t *)g_geo_gpu_stat.contents : NULL;
    if (mode == GGPU_IND_ARRAYS) {
        EXPECT("indirect arrays: zero mdi_wait", 0, (int)(g_mdi_waits - w0));
        EXPECT("indirect arrays: gpu setup recorded", 1, st && st[1] == 1 && st[0] == 0);
        EXPECT("indirect arrays: 4 GS invocations", 4, (int)cnt_mem[0]);
        EXPECT("indirect arrays: all 4 (v,i) quads rendered", 1, px_red(1, 3) && px_red(2, 3) && px_red(1, 4) && px_red(2, 4));
    } else if (mode == GGPU_IND_ZERO) {
        EXPECT("indirect zero: zero mdi_wait", 0, (int)(g_mdi_waits - w0));
        EXPECT("indirect zero: zero overflows", 1, st && st[0] == 0);
        EXPECT("indirect zero: zero GS invocations", 0, (int)cnt_mem[0]);
        int any = 0; for (int i = 0; i < 64 * 64; i++) any |= px[i * 4];
        EXPECT("indirect zero: frame stays black", 0, any);
    } else if (mode == GGPU_IDX_U8 || mode == GGPU_IDX_U16 || mode == GGPU_IDX_U32 || mode == GGPU_IDX_IND) {
        EXPECT("indexed gpu setup: zero mdi_wait", 0, (int)(g_mdi_waits - w0));
        EXPECT("indexed gpu setup: gpu setup recorded", 1, st && st[1] == 1 && st[0] == 0);
        EXPECT("indexed gpu setup: 4 GS invocations", 4, (int)cnt_mem[0]);
        EXPECT("indexed gpu setup: (v=3,5 x i=1,2) quads rendered", 1, px_red(3, 1) && px_red(5, 1) && px_red(3, 2) && px_red(5, 2));
    } else if (mode == GGPU_OVERFLOW) {
        EXPECT("overflow: zero mdi_wait on tripping draw", 0, (int)(g_mdi_waits - w0));
        EXPECT("overflow: flagged in g_geo_gpu_stat[0]", 1, st && st[0] == 1);
        EXPECT("overflow: zero GS invocations (no OOB)", 0, (int)cnt_mem[0]);
        // Subsequent valid indirect draw after overflow must fall back cleanly to CPU geo_prep and render
        size_t u2 = 0;
        #define E2(OP, X) do { size_t z = (8 + sizeof(X) + 7) & ~7ull; op_hdr h = {OP, (uint32_t)z}; memcpy(cmd + u2, &h, 8); memcpy(cmd + u2 + 8, &(X), sizeof(X)); u2 += z; } while (0)
        E2(OP_SET_RT, rt); E2(OP_VIEWPORTS, vp); E2(OP_CLEAR_COLOR, cl); E2(OP_BIND_PROGRAM, bcp); E2(OP_BIND_SSBO, bs0); E2(OP_BIND_SSBO, bs1); E2(OP_DISPATCH, dp);
        E2(OP_BIND_PROGRAM, bgp); E2(OP_BIND_SSBO, bgs);
        p_draw d2 = {.prim = 0, .ind = (uint64_t)(ind_mem + 4)}; E2(OP_DRAW, d2);
        memcpy(cmd + u2, &end, 8);
        #undef E2
        uint64_t w1 = g_mdi_waits;
        state_reset(); memset(&R, 0, sizeof R); mtl_set_frame(250); mtl_sub_begin(); mtl_exec(cmd);
        [blit() copyFromTexture:tex_mtl(&target) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(64, 64, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:64 * 4 destinationBytesPerImage:64 * 64 * 4];
        finish();
        EXPECT("after overflow: falls back to CPU mdi_wait", 1, (int)(g_mdi_waits - w1));
        EXPECT("after overflow: fallback renders (v=2,i=4)", 1, cnt_mem[0] == 1 && px_red(2, 4));
        memset(g_geo_gpu_stat.contents, 0, 16);
    } else if (mode == GGPU_OFF) {
        EXPECT("DM_NVN_GEOMETRY_GPU=0: falls back to mdi_wait", 1, (int)(g_mdi_waits - w0));
        EXPECT("DM_NVN_GEOMETRY_GPU=0: renders identical 4 quads", 1, cnt_mem[0] == 4 && px_red(1, 3) && px_red(2, 3) && px_red(1, 4) && px_red(2, 4));
    }
    g_geo_gpu_on = 1;
    res_remove(rb);
    mtl_tex_release(&target); mtl_pool_del(cmd); mtl_drain(); free(cmd);
}
static void geo_big_fits_contract(void) {
    mtl_sub_begin();
    uint64_t g0 = geo_big_take(40ull << 20);   // allocates one 64 MiB private block
    EXPECT("geo_big_fits: remaining 24 MiB fits in existing 64 MiB block", 1, geo_big_fits(20ull << 20));
    EXPECT("geo_big_fits: 40 MiB does not fit alongside 40 MiB (stops hoisting before new allocation)", 0, geo_big_fits(40ull << 20));
    geo_big_reset();
    EXPECT("geo_big_fits: after geo_big_reset, 64 MiB fits again in same block", 1, geo_big_fits(64ull << 20));
    uint64_t g1 = geo_big_take(40ull << 20);
    EXPECT("geo_big_reset reuses the same private block address", 1, g0 == g1);
    finish();
    geo_big_trim(0, NULL);
    res_commit();
}
int main(int argc,char **argv){@autoreleasepool{
    if(argc>1&&!strcmp(argv[1],"--access-bench"))return access_benchmark();
    access_contract();drain_contract();mtl_init();empty_stream_contract();dependency(DEP_STORAGE);dependency(DEP_UNIFORM);dependency(RUN_EMPTY_STREAM);dependency(NORUN_UNALIGNED_STREAM);
    for(int m=GGPU_IND_ARRAYS;m<=GGPU_OFF;m++)gpu_setup_case(m);
    geo_big_fits_contract();
    printf("t_geometry_hazards: %d checks, %d failed\n",checks,failed);return failed!=0;
}}
