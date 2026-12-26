// Initial ASTC image data exists before registration in a CPU_UNCACHED or CPU_CACHED pool, with no flush.
// Every mip must sample its literal color at first use. The storage stays the content: a later CPU write is
// re-uploaded, and a new texture object over rewritten storage samples the new data, not the earlier upload.
// An uncompressed 3D texture with no IMAGE / COMPRESSIBLE flag is taken from its storage the same way (Xenoblade Chronicles 3's 10x10x10
// particle steering fields, GitHub issue #1011); with IMAGE it stays a GPU texture. IMAGE does not keep a block-compressed texture out (Pokemon Pokopia's icons).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label,c) do {checks++;if(!(c)){failed++;fprintf(stderr,"FAIL: %s\n",label);}}while(0)
static void finish(void) { CHECK("submission completes",mtl_wait(mtl_sub_commit(),5000000000ull)); CHECK("GPU has no error",!mtl_last_commit_error()); }
static const uint16_t colors[4][4]={{0,65535,0,65535},{65535,0,0,65535},{0,0,65535,65535},{65535,65535,0,65535}};
static void fill(tex_t *t,void *mem,int first){   // level lv gets colors[(first+lv)%4]
    for(int lv=0;lv<3;lv++){
        unsigned w=12u>>lv,blocks=(w+5)/6;uint8_t linear[64];
        for(unsigned i=0;i<blocks*blocks;i++){static const uint8_t head[8]={0xfc,0xfd,0xff,0xff,0xff,0xff,0xff,0xff};memcpy(linear+i*16,head,8);memcpy(linear+i*16+8,colors[(first+lv)%4],8);}
        CHECK("fixture swizzle succeeds",!nvn_swizzle(&t->d,lv,0,linear,blocks*16,mem));
    }
}
static void expect(id<MTLTexture> image,int first,const char *label){
    NSError *error=nil;
    static id<MTLComputePipelineState> ps;static id<MTLCommandQueue> queue;
    if(!ps){id<MTLLibrary> lib=[g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;kernel void read_mips(texture2d<float> t[[texture(0)]],device float4 *o[[buffer(0)]],uint lv[[thread_position_in_grid]]){constexpr sampler s(coord::normalized,filter::nearest,mip_filter::nearest);o[lv]=t.sample(s,float2(.5),level(lv));}" options:nil error:&error];
        id<MTLFunction> fn=[lib newFunctionWithName:@"read_mips"];ps=fn?[g_dev newComputePipelineStateWithFunction:fn error:&error]:nil;queue=[g_dev newCommandQueue];}
    CHECK("mip probe compiles",ps!=nil);if(!ps||!image)return;
    id<MTLBuffer> result=[g_dev newBufferWithLength:48 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLComputeCommandEncoder> ce=[cb computeCommandEncoder];
    [ce setComputePipelineState:ps];[ce setTexture:image atIndex:0];[ce setBuffer:result offset:0 atIndex:0];[ce dispatchThreadgroups:MTLSizeMake(3,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];[ce endEncoding];[cb commit];[cb waitUntilCompleted];
    CHECK("mip readback completes",cb.status==MTLCommandBufferStatusCompleted);
    float *out=result.contents;for(int lv=0;lv<3;lv++)for(int c=0;c<4;c++)CHECK(label,fabsf(out[lv*4+c]-(colors[(first+lv)%4][c]?1.f:0.f))<.001f);
}
static void run(int format, uint64_t serial, uint32_t pool_flags, int c0, uint32_t tex_flags) {   // c0: the first fill's colour (distinct per run: a run's pool and storage may reuse an earlier run's addresses)
    const int late_fill = (tex_flags & NVN_TEXTURE_FLAGS_SPARSE) != 0;
    size_t pool_size = late_fill ? 131072 : 65536;
    void *mem=NULL; if(posix_memalign(&mem,getpagesize(),pool_size))abort(); memset(mem,0,pool_size);
    pool_t pool={.magic=MAGIC('P','O','O','L'),.mem=mem,.size=pool_size,.flags=pool_flags};
    mtl_pool_add(mem,pool_size);
    tex_t t={.magic=MAGIC('T','E','X',0),.serial=serial,.pool=&pool,.mem=mem};
    t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D,.format=format,.width=12,.height=12,.depth=1,.levels=3,.samples=1,.flags=tex_flags};
    nvn_tex_layout(&t.d,&t.L);
    if (!late_fill) fill(&t,mem,c0);
    mtl_tex_init(&t);
    if (late_fill) {
        // Bloodstained resolves textures with sparse layout in ordinary CPU-visible storage before filling them;
        // verify through the registered texture-ID fast path (tex_fast), which must keep view_pkg set for them.
        mtl_reg_tex(1, &t, NULL);
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> init_img = (__bridge id<MTLTexture>)tex_fast(1);
        int vp = g_treg[1].view_pkg;
        os_unfair_lock_unlock(&g_rmu);
        CHECK("unfilled sparse-layout ASTC texture resolves via tex_fast with view_pkg", init_img != nil && vp);
        finish();
        dm_guest_write_prepare(mem, t.L.size);
        fill(&t,mem,c0);
    }
    mtl_sub_begin();
    id<MTLTexture> image = nil;
    if (late_fill) { os_unfair_lock_lock(&g_rmu); image = (__bridge id<MTLTexture>)tex_fast(1); os_unfair_lock_unlock(&g_rmu); }
    else image = tex_mtl(&t);
    CHECK("ASTC texture resolves",image!=nil);finish();
    expect(image,c0,"literal ASTC mip color at first use");
    uint8_t *staging = (uint8_t *)mem + 65536;
    if (late_fill) CHECK("staging holds the first mip", !nvn_deswizzle(&t.d, 0, 0, mem, staging, 32));
    // A later CPU write is the texture's content (a block-compressed texture is never rendered into, and GPU copies into it reach its storage too)
    dm_guest_write_prepare(mem,t.L.size);fill(&t,mem,c0+1);mtl_sub_begin();
    id<MTLTexture> again = nil;
    if (late_fill) { os_unfair_lock_lock(&g_rmu); again = (__bridge id<MTLTexture>)tex_fast(1); os_unfair_lock_unlock(&g_rmu); }
    else again = tex_mtl(&t);
    finish();
    expect(again,c0+1,"a later CPU write is re-uploaded");
    if (late_fill) {
        p_copy_b2t copy = {.tex = &t, .src = (uint64_t)(uintptr_t)staging, .r = {.width = 12, .height = 12, .depth = 1}};
        mtl_sub_begin();
        copy_b2t(&copy, sizeof copy);
        finish();
        uint8_t stored[64];
        CHECK("a GPU copy is written back to sparse-layout storage", !nvn_deswizzle(&t.d, 0, 0, mem, stored, 32) && !memcmp(stored, staging, sizeof stored));
        mtl_reg_tex(1, NULL, NULL);
    }
    // A new texture object with the same description over the rewritten storage (GitHub issue #568): its own upload, not the earlier object's texture
    dm_guest_write_prepare(mem,t.L.size);fill(&t,mem,c0+2);
    tex_t u=t;u.serial=serial+100;mtl_tex_init(&u);mtl_sub_begin();id<MTLTexture> other=tex_mtl(&u);finish();
    expect(other,c0+2,"a new object over rewritten storage samples the new data");
    mtl_tex_release(&u);mtl_tex_release(&t);
    mtl_pool_del(mem);mtl_drain();free(mem);
}
// Each slice z of a 4x4x4 RGBA8 3D texture holds the colour {z*40+1, z*40+2, z*40+3, 255}
static void run3d(uint64_t serial, uint32_t tex_flags, int want) {
    void *mem=NULL; if(posix_memalign(&mem,getpagesize(),65536))abort(); memset(mem,0,65536);
    pool_t pool={.magic=MAGIC('P','O','O','L'),.mem=mem,.size=65536,.flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED|NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem,65536);
    tex_t t={.magic=MAGIC('T','E','X',0),.serial=serial,.pool=&pool,.mem=mem};
    t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_3D,.format=NVN_FORMAT_RGBA8,.width=4,.height=4,.depth=4,.levels=1,.samples=1,.flags=tex_flags};
    nvn_tex_layout(&t.d,&t.L);
    uint8_t linear[4*4*4*4];for(int z=0;z<4;z++)for(int i=0;i<16;i++){uint8_t *p=linear+(z*16+i)*4;p[0]=z*40+1;p[1]=z*40+2;p[2]=z*40+3;p[3]=255;}
    CHECK("3D fixture swizzle succeeds",!nvn_swizzle(&t.d,0,0,linear,16,mem));
    CHECK(want?"an uncompressed 3D texture with no IMAGE flag is taken from its storage":"a 3D image keeps its GPU content",tex_cpu_content(&t)==want);
    mtl_tex_init(&t);mtl_sub_begin();id<MTLTexture> image=tex_mtl(&t);
    CHECK("3D texture resolves",image!=nil);finish();
    if(want&&image){
        NSError *error=nil;static id<MTLComputePipelineState> ps;static id<MTLCommandQueue> queue;
        if(!ps){id<MTLLibrary> lib=[g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;kernel void read_slices(texture3d<float,access::read> t[[texture(0)]],device float4 *o[[buffer(0)]],uint z[[thread_position_in_grid]]){o[z]=t.read(uint3(1,2,z));}" options:nil error:&error];
            ps=[g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"read_slices"] error:&error];queue=[g_dev newCommandQueue];}
        CHECK("3D probe compiles",ps!=nil);
        if(ps){id<MTLBuffer> result=[g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLComputeCommandEncoder> ce=[cb computeCommandEncoder];
            [ce setComputePipelineState:ps];[ce setTexture:image atIndex:0];[ce setBuffer:result offset:0 atIndex:0];[ce dispatchThreadgroups:MTLSizeMake(4,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];[ce endEncoding];[cb commit];[cb waitUntilCompleted];
            float *out=result.contents;int ok=cb.status==MTLCommandBufferStatusCompleted;
            for(int z=0;z<4;z++)for(int c=0;c<3;c++)ok&=fabsf(out[z*4+c]*255.f-(float)(z*40+1+c))<.5f;
            CHECK("every slice of the 3D texture holds the CPU's texels at first use",ok);}
    }
    mtl_tex_release(&t);mtl_pool_del(mem);mtl_drain();free(mem);
}
static void sparse_cpu_alias(void) {
    tex_t texture = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 9770};
    texture.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8,
                             .width = 12, .height = 12, .depth = 1, .levels = 3, .samples = 1,
                             .flags = NVN_TEXTURE_FLAGS_SPARSE};
    nvn_tex_layout(&texture.d, &texture.L);
    size_t page = getpagesize(), bytes = (texture.L.size + page - 1) & ~(page - 1);
    void *mem = NULL;
    if (posix_memalign(&mem, page, bytes)) abort();
    memset(mem, 0, bytes);
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem, .size = bytes,
                   .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    texture.pool = &pool;
    texture.mem = mem;
    mtl_pool_add(mem, bytes);
    mtl_tex_init(&texture);
    mtl_sub_begin();
    CHECK("empty sparse layout resolves before reuse", tex_mtl(&texture) != nil);
    finish();

    dm_guest_write_prepare(mem, texture.L.size);
    for (unsigned lv = 0; lv < 3; lv++) {
        unsigned w = 12u >> lv;
        uint8_t linear[12 * 12 * 4];
        for (unsigned i = 0; i < w * w; i++)
            for (unsigned c = 0; c < 4; c++) linear[i * 4 + c] = colors[lv][c] >> 8;
        CHECK("sparse texture swizzle succeeds", !nvn_swizzle(&texture.d, lv, 0, linear, w * 4, mem));
    }
    tex_t next = texture;
    next.serial++;
    mtl_tex_init(&next);
    mtl_sub_begin();
    id<MTLTexture> image = tex_mtl(&next);
    CHECK("populated sparse layout resolves", image != nil);
    finish();
    expect(image, 0, "sparse sampled mip uses the CPU texels over the old alias");
    mtl_tex_release(&next);
    mtl_tex_release(&texture);
    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
}

// DM_TEST_UP_LOST=1: the GPU drops the upload batch that gives every texture below its first content, as it does while it recovers from an error. A texture taken from its storage (NvPkg)
// was uploaded again at its next use; one filled once, as a GPU texture (tex_init_fill, tex_zero_fill), stayed as the drop left it. It is filled again unless the GPU has written it since.
// The switch only reports the batch as dropped, so the test takes the texels away itself (lost)
static id<MTLCommandQueue> g_own;   // the test's own queue: the host does not see what it writes
static void texels(id<MTLTexture> image,const tex_t *t,uint8_t *cpu,int into){   // every level and layer, packed one after another
    int bw,bh,bpb=nvn_fmt_bpb(t->d.format,&bw,&bh);size_t off=0;id<MTLBuffer> b=[g_dev newBufferWithLength:1<<18 options:MTLResourceStorageModeShared];
    if(!image||!b){CHECK("a texture and a buffer to copy between",0);return;}
    if(into)memcpy(b.contents,cpu,b.length);
    if(!g_own)g_own=[g_dev newCommandQueue];
    id<MTLCommandBuffer> cb=[g_own commandBuffer];id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    for(unsigned l=0;l<image.mipmapLevelCount;l++)for(unsigned y=0;y<image.arrayLength;y++){
        NSUInteger w=MAX(image.width>>l,1u),h=MAX(image.height>>l,1u),row=(w+(NSUInteger)bw-1)/(NSUInteger)bw*(NSUInteger)bpb,bytes=row*((h+(NSUInteger)bh-1)/(NSUInteger)bh);
        if(into)[e copyFromBuffer:b sourceOffset:off sourceBytesPerRow:row sourceBytesPerImage:bytes sourceSize:MTLSizeMake(w,h,1) toTexture:image destinationSlice:y destinationLevel:l destinationOrigin:MTLOriginMake(0,0,0)];
        else [e copyFromTexture:image sourceSlice:y sourceLevel:l sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(w,h,1) toBuffer:b destinationOffset:off destinationBytesPerRow:row destinationBytesPerImage:bytes];
        off+=bytes;
    }
    [e endEncoding];[cb commit];[cb waitUntilCompleted];CHECK("the test's own copy completes",cb.status==MTLCommandBufferStatusCompleted);
    if(!into)memcpy(cpu,b.contents,b.length);
}
static uint8_t pattern(int seed,size_t i){return seed?(uint8_t)(i*31+(size_t)seed*17+(i>>8)*7+1):0;}   // seed 0: storage of zeros
static void storage_pattern(const tex_t *t,int seed){   // the storage's texels, in the order texels() packs them
    int bw,bh,bpb=nvn_fmt_bpb(t->d.format,&bw,&bh);static uint8_t linear[1<<18];size_t off=0;unsigned layers=t->d.target==NVN_TEXTURE_TARGET_2D_ARRAY?t->d.depth:1;
    for(unsigned l=0;l<t->d.levels;l++)for(unsigned y=0;y<layers;y++){
        size_t row=(size_t)((MAX(t->d.width>>l,1u)+(unsigned)bw-1)/(unsigned)bw)*(size_t)bpb,bytes=row*((MAX(t->d.height>>l,1u)+(unsigned)bh-1)/(unsigned)bh);
        for(size_t i=0;i<bytes;i++)linear[i]=pattern(seed,off+i);
        CHECK("fixture swizzle succeeds",!nvn_swizzle(&t->d,l,y,linear,row,t->mem));off+=bytes;
    }
}
static size_t wrong(id<MTLTexture> image,const tex_t *t,int seed,int red){   // bytes that are not the storage's; red: but for the 4x4 texels at 2,2, which the GPU made red
    static uint8_t got[1<<18];texels(image,t,got,0);int bw,bh,bpb=nvn_fmt_bpb(t->d.format,&bw,&bh);size_t off=0,bad=0;
    for(unsigned l=0;l<image.mipmapLevelCount;l++)for(unsigned y=0;y<image.arrayLength;y++){
        size_t w=MAX(image.width>>l,1u),row=(w+(size_t)bw-1)/(size_t)bw*(size_t)bpb,bytes=row*((MAX(image.height>>l,1u)+(size_t)bh-1)/(size_t)bh);
        for(size_t i=0;i<bytes;i++){
            size_t tx=i%row/(size_t)bpb,ty=i/row;int in=red&&!l&&!y&&tx>=2&&tx<6&&ty>=2&&ty<6;
            bad+=got[off+i]!=(in?(i%4==0||i%4==3?255:0):pattern(seed,off+i));
        }
        off+=bytes;
    }
    return bad;
}
static id<MTLTexture> by_id(int tid){os_unfair_lock_lock(&g_rmu);__strong id<MTLTexture> image=tex_by_id(tid);os_unfair_lock_unlock(&g_rmu);return image;}
// The host's table of GPU writes is hashed: a lost texture that shares a slot with one the GPU wrote may have been written too, so it is left as it is. Addresses differ from run to run
static int shares_slot(id<MTLTexture> a,id<MTLTexture> b){
    while(a.parentTexture)a=a.parentTexture;
    while(b.parentTexture)b=b.parentTexture;
    if(a==b)return 0;
    const void *pa[2]={(__bridge const void *)a,(__bridge const void *)a.heap},*pb[2]={(__bridge const void *)b,(__bridge const void *)b.heap};
    for(int i=0;i<2;i++)for(int j=0;j<2;j++)if(pa[i]&&pb[j]&&tex_wf_slot(pa[i])==tex_wf_slot(pb[j]))return 1;
    return 0;
}
static void draw_red(tex_t *t){   // nvnCommandBufferClearTexture of the 4x4 texels at 2,2
    struct{op_hdr head;p_clear_tex clear;op_hdr end;} ops;memset(&ops,0,sizeof ops);
    ops.head=(op_hdr){.op=OP_CLEAR_TEX,.size=sizeof(op_hdr)+sizeof(p_clear_tex)};ops.end=(op_hdr){.op=OP_END,.size=sizeof(op_hdr)};
    ops.clear.tex=t;ops.clear.r=(NVNcopyRegion){2,2,0,4,4,1};ops.clear.mask=15;ops.clear.c.f[0]=ops.clear.c.f[3]=1;
    mtl_exec((const uint8_t *)&ops);
}
static void dropped_fill(void){
    enum{SAMPLED,BY_ID,BC,ARRAY,IMAGE,ZEROS,DRAWN,DRAWN_LATER,TWIN,TWIN_SRGB,LEVELS,LEVEL0,PACKAGED,GONE,N,SLOT=1<<16};
    static const struct{const char *what;int format,target,flags,levels,at,seed;} c[N]={   // at: the 64 KB of the pool it lies in
        [SAMPLED]={"a texture only sampled",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,3,0,1},
        [BY_ID]={"one sampled through its texture ID",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,1,2},
        [BC]={"a block-compressed one",NVN_FORMAT_RGBA_DXT1,NVN_TEXTURE_TARGET_2D,0,1,2,3},
        [ARRAY]={"an array",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D_ARRAY,0,2,3,4},
        [IMAGE]={"one shaders may write",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,NVN_TEXTURE_FLAGS_IMAGE,1,4,5},
        [ZEROS]={"a depth texture, which starts from zeros",NVN_FORMAT_DEPTH32F,NVN_TEXTURE_TARGET_2D,0,1,5,0},
        [DRAWN]={"one the GPU wrote in the same submission keeps what it wrote",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,6,6},
        [DRAWN_LATER]={"one the GPU writes at its next use gets the write over its content",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,7,7},
        [TWIN]={"one whose sRGB twin alone is used again",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,8,8},
        [TWIN_SRGB]={"the sRGB twin",NVN_FORMAT_RGBA8_SRGB,NVN_TEXTURE_TARGET_2D,0,1,8,8},
        [LEVELS]={"every level of one whose shorter mip chain alone is used again",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,3,9,9},
        [LEVEL0]={"the shorter mip chain",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,9,9},
        [PACKAGED]={"a packaged one (uploaded again before too)",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,10,10},
        [GONE]={"one never used again",NVN_FORMAT_RGBA8,NVN_TEXTURE_TARGET_2D,0,1,11,11},
    };
    void *mem=NULL;if(posix_memalign(&mem,(size_t)getpagesize(),N*SLOT))abort();memset(mem,0,N*SLOT);
    static pool_t pool;pool=(pool_t){.magic=MAGIC('P','O','O','L'),.mem=mem,.size=N*SLOT,.flags=NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS|NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem,N*SLOT);nvn_dirty_add_range(mem,N*SLOT);
    static tex_t t[N];__strong id<MTLTexture> image[N];static int stays[N];   // stays: not filled again (shares_slot)
    for(int i=0;i<N;i++){
        t[i]=(tex_t){.magic=MAGIC('T','E','X',0),.serial=9800+(uint64_t)i,.pool=&pool,.off=c[i].at*SLOT,.mem=(uint8_t *)mem+c[i].at*SLOT,.has_layout=i==PACKAGED};
        t[i].d=(nvn_texdesc){.target=c[i].target,.format=c[i].format,.flags=c[i].flags,.width=16,.height=16,.depth=c[i].target==NVN_TEXTURE_TARGET_2D_ARRAY?2:1,.levels=(uint32_t)c[i].levels,.samples=1};
        nvn_tex_layout(&t[i].d,&t[i].L);
        if(i!=TWIN_SRGB&&i!=LEVEL0&&i!=ZEROS)storage_pattern(&t[i],c[i].seed);
        mtl_tex_init(&t[i]);
    }
    mtl_reg_tex(1,&t[BY_ID],NULL);
    mtl_sub_begin();
    for(int i=0;i<N;i++)image[i]=i==BY_ID?by_id(1):tex_mtl(&t[i]);
    CHECK("the sRGB twin and the shorter mip chain are views",image[TWIN_SRGB].parentTexture==image[TWIN]&&image[LEVEL0].parentTexture==image[LEVELS]);
    draw_red(&t[DRAWN]);
    finish();up_wait_zero(&g_up_pending,WS_OLDQ);
    CHECK("the upload batch is reported as dropped",atomic_load(&g_up_lost_n)>0);
    for(int i=0;i<N;i++)CHECK("the first batch gave every texture its content",!wrong(image[i],&t[i],c[i].seed,i==DRAWN));
    static uint8_t junk[1<<18];memset(junk,0xCD,sizeof junk);
    for(int i=0;i<N;i++)if(i!=DRAWN&&!image[i].parentTexture)texels(image[i],&t[i],junk,1);   // lost: as if the batch had not run. DRAWN keeps the GPU's write, and what a second fill would take from it shows

    mtl_sub_begin();
    draw_red(&t[DRAWN_LATER]);
    for(int i=0;i<N;i++){
        if(i==TWIN||i==LEVELS||i==GONE)continue;
        id<MTLTexture> now=i==BY_ID?by_id(1):tex_mtl(&t[i]);
        if(i==PACKAGED)image[i]=now;else CHECK("a GPU texture stays the same texture",now==image[i]);
    }
    finish();
    for(int i=0;i<N;i++){
        if(i==GONE)continue;
        size_t bad=wrong(image[i],&t[i],c[i].seed,i==DRAWN||i==DRAWN_LATER);
        stays[i]=i!=PACKAGED&&i!=DRAWN&&(shares_slot(image[i],image[DRAWN])||(i!=DRAWN_LATER&&shares_slot(image[i],image[DRAWN_LATER])));
        printf("  %-68s %s (%zu bytes wrong)%s\n",c[i].what,bad?"LOST":"ok",bad,stays[i]?", as it must be: it shares a slot with a written one":"");CHECK(c[i].what,!bad==!stays[i]);
    }
    // The record empties: every texture used again is out of it, and one released without another use does not keep it (each look at a packaged texture searches it under a lock while it does)
    CHECK("only the texture not used again is left in the record",atomic_load(&g_up_lost_n)==1);
    __weak id<MTLTexture> gone=image[GONE];
    @autoreleasepool{image[GONE]=nil;mtl_tex_release(&t[GONE]);mtl_alias_drop_range(&pool,mem,(uint64_t)c[GONE].at*SLOT,SLOT);mtl_drain();mtl_sub_begin();finish();mtl_drain();defer_drain_wait();res_commit();}
    CHECK("fixture: the texture is released",!gone);
    mtl_sub_begin();tex_mtl(&t[PACKAGED]);finish();
    CHECK("a released texture leaves the record",!atomic_load(&g_up_lost_n));
    // A batch dropped later (the switch drops one, so these are put into the record as up_flush does): the second fill can be lost too, and a write of a later submission stays as well
    mtl_sub_begin();draw_red(&t[BY_ID]);finish();
    static const int later[]={SAMPLED,BY_ID,DRAWN_LATER};
    texels(image[SAMPLED],&t[SAMPLED],junk,1);
    os_unfair_lock_lock(&g_up_lost_lk);for(int i=0;i<3;i++)[g_up_lost addObject:image[later[i]]];atomic_store(&g_up_lost_n,3);os_unfair_lock_unlock(&g_up_lost_lk);
    mtl_sub_begin();for(int i=0;i<3;i++)tex_mtl(&t[later[i]]);finish();
    stays[SAMPLED]|=shares_slot(image[SAMPLED],image[BY_ID]);
    CHECK("a second fill that was dropped is made again",!wrong(image[SAMPLED],&t[SAMPLED],c[SAMPLED].seed,0)==!stays[SAMPLED]);
    CHECK("one the GPU wrote in a later submission keeps what it wrote",!wrong(image[BY_ID],&t[BY_ID],c[BY_ID].seed,1)==!stays[BY_ID]);
    CHECK("one the GPU wrote in the submission of its second fill keeps what it wrote",!wrong(image[DRAWN_LATER],&t[DRAWN_LATER],c[DRAWN_LATER].seed,1)==!stays[DRAWN_LATER]);
    CHECK("the record is empty",!atomic_load(&g_up_lost_n));
    mtl_reg_tex(1,NULL,NULL);for(int i=0;i<N;i++)if(i!=GONE)mtl_tex_release(&t[i]);
    mtl_drain();mtl_alias_drop_pool(&pool);nvn_dirty_remove_range(mem);mtl_pool_del(mem);mtl_drain();free(mem);
}

int main(void){@autoreleasepool{mtl_init();
    if(getenv("DM_TEST_UP_LOST")){dropped_fill();printf("t_initial_uncached: %d checks, %d failed\n",checks,failed);return failed!=0;}
    const uint32_t uncached=NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED|NVN_MEMORY_POOL_FLAGS_GPU_CACHED,cached=NVN_MEMORY_POOL_FLAGS_CPU_CACHED|NVN_MEMORY_POOL_FLAGS_GPU_CACHED;
    run(NVN_FORMAT_RGBA_ASTC_6x6,9750,uncached,0,0);run(NVN_FORMAT_RGBA_ASTC_6x6_SRGB,9751,uncached,0,0);run(NVN_FORMAT_RGBA_ASTC_6x6,9752,cached,3,0);
    run(NVN_FORMAT_RGBA_ASTC_6x6,9753,uncached,1,NVN_TEXTURE_FLAGS_IMAGE);   // IMAGE on a block-compressed format: shaders cannot write it (Pokemon Pokopia's icons)
    run(NVN_FORMAT_RGBA_ASTC_6x6_SRGB,9754,uncached,2,NVN_TEXTURE_FLAGS_SPARSE);
    run3d(9760,0,1);run3d(9761,NVN_TEXTURE_FLAGS_IMAGE,0);
    sparse_cpu_alias();
    printf("t_initial_uncached: %d checks, %d failed\n",checks,failed);return failed!=0;}}
