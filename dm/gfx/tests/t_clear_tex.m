// Texture clears preserve channels and pixels outside their explicit mask and region.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr,"FAIL: %s\n",label); } } while (0)

int main(void) { @autoreleasepool {
    CHECK(setenv("DM_NVN_PASSDUMP", "0", 1) == 0, "enable pass dump for frame zero");
    mtl_init(); id<MTLCommandQueue> queue=[g_dev newCommandQueue];
    CHECK(passdump(), "null clear runs with pass-dump diagnostics enabled");
    clear_tex(&(p_clear_tex){0});   // A missing texture must also be safe in pass-dump diagnostics.
    struct { int mask, x, y, w, h, layer, level, ui; const char *label; } cases[]={
        {8,0,0,8,8,0,0,0,"alpha-only clear preserves RGB"},
        {5,2,1,3,2,0,0,0,"masked rectangle preserves other pixels and channels"},
        {15,2,1,3,2,0,0,0,"whole-channel rectangle"},
        {8,0,0,4,4,1,1,0,"mip and array layer selection"},
        {8,0,0,8,8,0,0,1,"integer alpha clear preserves exact values"},
        {0,0,0,8,8,0,0,0,"empty channel mask writes nothing"},
        {15,0,0,8,8,0,0,0,"whole clear keeps load-action path"},
    };
    for(unsigned i=0;i<sizeof cases/sizeof *cases;i++) {
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99601+i};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D_ARRAY,.format=cases[i].ui?NVN_FORMAT_RGBA8UI:NVN_FORMAT_RGBA8,.width=8,.height=8,.depth=2,.levels=2,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,"target allocates"); if(!base)continue;
        for(int layer=0;layer<2;layer++)for(int lv=0;lv<2;lv++) {
            MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
            rp.colorAttachments[0].texture=base;rp.colorAttachments[0].slice=layer;rp.colorAttachments[0].level=lv;
            rp.colorAttachments[0].loadAction=MTLLoadActionClear;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
            rp.colorAttachments[0].clearColor=cases[i].ui?MTLClearColorMake(17,34,51,68):MTLClearColorMake(17./255,34./255,51./255,68./255);
            id<MTLCommandBuffer> cb=[queue commandBuffer];[[cb renderCommandEncoderWithDescriptor:rp] endEncoding];[cb commit];[cb waitUntilCompleted];
        }
        res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
        state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
        // ClearTexture uses its region, independently of the current draw scissor.
        R.has_sc=1;R.sc=(p_scissor){0,0,1,1};
        struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
        ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
        ops.clear=(p_clear_tex){.tex=&t,.has_view=1,.is_uint=cases[i].ui,.mask=cases[i].mask,
            .r={cases[i].x,cases[i].y,0,cases[i].w,cases[i].h,1}};
        ops.clear.view=(view_t){.set_levels=1,.base_level=cases[i].level,.set_layers=1,.min_layer=cases[i].layer};
        for(int ch=0;ch<4;ch++)if(cases[i].ui)ops.clear.c.u[ch]=201+ch;else ops.clear.c.f[ch]=(201.+ch)/255;
        ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
        CHECK(!mtl_last_commit_error(),"production texture clear completes");
        int valid=1;
        for(int layer=0;layer<2;layer++)for(int lv=0;lv<2;lv++) {
            int size=8>>lv;id<MTLBuffer> out=[g_dev newBufferWithLength:256*size options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
            [en copyFromTexture:base sourceSlice:layer sourceLevel:lv sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(size,size,1) toBuffer:out destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*size];
            [en endEncoding];[cb commit];[cb waitUntilCompleted];CHECK(cb.status==MTLCommandBufferStatusCompleted,"readback completes");
            uint8_t *p=out.contents;
            for(int y=0;y<size;y++)for(int x=0;x<size;x++)for(int ch=0;ch<4;ch++) {
                int hit=layer==cases[i].layer&&lv==cases[i].level&&x>=cases[i].x&&x<cases[i].x+cases[i].w&&y>=cases[i].y&&y<cases[i].y+cases[i].h&&(cases[i].mask&(1<<ch));
                valid&=p[y*256+x*4+ch]==(hit?201+ch:17*(ch+1));
            }
        }
        CHECK(valid,cases[i].label);printf("%s: %s\n",cases[i].label,valid?"PASS":"FAIL");mtl_tex_release(&t);
    }
    // Multi-slice full-level clear_tex uses one layered render encoder (renderTargetArrayLength = nz).
    {   // 2DArray 8x8x4 RGBA8Unorm: clear slices 1..2 to (201,202,203,204)
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99701};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D_ARRAY,.format=NVN_FORMAT_RGBA8,.width=8,.height=8,.depth=4,.levels=1,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,"2DArray multi-slice allocates");
        if(base) {
            for(int s=0;s<4;s++) {
                MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
                rp.colorAttachments[0].texture=base;rp.colorAttachments[0].slice=s;rp.colorAttachments[0].level=0;
                rp.colorAttachments[0].loadAction=MTLLoadActionClear;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
                rp.colorAttachments[0].clearColor=MTLClearColorMake(17./255,34./255,51./255,68./255);
                id<MTLCommandBuffer> cb=[queue commandBuffer];[[cb renderCommandEncoderWithDescriptor:rp] endEncoding];[cb commit];[cb waitUntilCompleted];
            }
            res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
            state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
            uint64_t enc0=g_cm_enc;
            struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
            ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
            ops.clear=(p_clear_tex){.tex=&t,.mask=0xf,.r={0,0,1,8,8,2}};
            for(int ch=0;ch<4;ch++) ops.clear.c.f[ch]=(201.+ch)/255;
            ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
            mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
            CHECK(!mtl_last_commit_error(),"2DArray multi-slice clear completes");
            CHECK(g_cm_enc-enc0==1,"2DArray multi-slice uses 1 encoder");
            int valid=1;
            for(int s=0;s<4;s++) {
                id<MTLBuffer> out=[g_dev newBufferWithLength:256*8 options:MTLResourceStorageModeShared];
                id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
                [en copyFromTexture:base sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:out destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8];
                [en endEncoding];[cb commit];[cb waitUntilCompleted];
                uint8_t *p=out.contents;
                for(int y=0;y<8;y++)for(int x=0;x<8;x++)for(int ch=0;ch<4;ch++)
                    valid&=p[y*256+x*4+ch]==((s>=1&&s<=2)?201+ch:17*(ch+1));
            }
            CHECK(valid,"multi-slice 2DArray clear");printf("multi-slice 2DArray clear: %s\n",valid?"PASS":"FAIL");
            mtl_tex_release(&t);
        }
    }
    for(int c3d=0;c3d<2;c3d++) {   // 3D R32Uint 8x8x8: zero (c3d=0) and non-zero (c3d=1) depth planes 1..6
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99702+(unsigned)c3d};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_3D,.format=NVN_FORMAT_R32UI,.width=8,.height=8,.depth=8,.levels=1,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,c3d?"3D non-zero allocates":"3D zero allocates");
        if(!base) continue;
        for(int z=0;z<8;z++) {
            MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
            rp.colorAttachments[0].texture=base;rp.colorAttachments[0].depthPlane=z;rp.colorAttachments[0].level=0;
            rp.colorAttachments[0].loadAction=MTLLoadActionClear;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
            rp.colorAttachments[0].clearColor=MTLClearColorMake(0xCAFEBABEu,0,0,0);
            id<MTLCommandBuffer> cb=[queue commandBuffer];[[cb renderCommandEncoderWithDescriptor:rp] endEncoding];[cb commit];[cb waitUntilCompleted];
        }
        res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
        state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
        uint64_t enc0=g_cm_enc;
        uint32_t want=c3d?0x12345678u:0u;
        struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
        ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
        ops.clear=(p_clear_tex){.tex=&t,.is_uint=1,.mask=0xf,.r={0,0,1,8,8,6},.c={.u={want,0,0,0}}};
        ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
        CHECK(!mtl_last_commit_error(),c3d?"3D non-zero clear completes":"3D zero clear completes");
        CHECK(g_cm_enc-enc0==1,c3d?"3D non-zero uses 1 encoder":"3D zero uses 1 encoder");
        int valid=1;
        id<MTLBuffer> out=[g_dev newBufferWithLength:256*8*8 options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
        [en copyFromTexture:base sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,8) toBuffer:out destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8];
        [en endEncoding];[cb commit];[cb waitUntilCompleted];
        const uint8_t *raw=out.contents;
        for(int z=0;z<8;z++)for(int y=0;y<8;y++)for(int x=0;x<8;x++) {
            uint32_t v=0; memcpy(&v,raw+z*256*8+y*256+x*4,4);
            valid&=v==((z>=1&&z<=6)?want:0xCAFEBABEu);
        }
        const char *lbl=c3d?"multi-slice 3D non-zero clear":"multi-slice 3D zero clear";
        CHECK(valid,lbl);printf("%s: %s\n",lbl,valid?"PASS":"FAIL");
        mtl_tex_release(&t);
    }
    {   // 3D R32Uint 16x16x8 mip level 1 (8x8x4) cleared via float ClearTexture (is_uint=0)
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99704};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_3D,.format=NVN_FORMAT_R32UI,.width=16,.height=16,.depth=8,.levels=2,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget|MTLTextureUsagePixelFormatView;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,"3D mip float-on-uint allocates");
        if(base) {
            for(int z=0;z<4;z++) {
                MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
                rp.colorAttachments[0].texture=base;rp.colorAttachments[0].depthPlane=z;rp.colorAttachments[0].level=1;
                rp.colorAttachments[0].loadAction=MTLLoadActionClear;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
                rp.colorAttachments[0].clearColor=MTLClearColorMake(0xCAFEBABEu,0,0,0);
                id<MTLCommandBuffer> cb=[queue commandBuffer];[[cb renderCommandEncoderWithDescriptor:rp] endEncoding];[cb commit];[cb waitUntilCompleted];
            }
            res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
            state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
            uint64_t enc0=g_cm_enc;
            struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
            ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
            ops.clear=(p_clear_tex){.tex=&t,.has_view=1,.is_uint=0,.mask=0xf,.r={0,0,1,8,8,2},.c={.f={42.7f,0,0,0}}};
            ops.clear.view=(view_t){.set_levels=1,.base_level=1};
            ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
            mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
            CHECK(!mtl_last_commit_error(),"3D mip float-on-uint clear completes");
            CHECK(g_cm_enc-enc0==1,"3D mip float-on-uint uses 1 encoder");
            int valid=1;
            id<MTLBuffer> out=[g_dev newBufferWithLength:256*8*4 options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
            [en copyFromTexture:base sourceSlice:0 sourceLevel:1 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,4) toBuffer:out destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8];
            [en endEncoding];[cb commit];[cb waitUntilCompleted];
            const uint8_t *raw=out.contents;
            for(int z=0;z<4;z++)for(int y=0;y<8;y++)for(int x=0;x<8;x++) {
                uint32_t v=0; memcpy(&v,raw+z*256*8+y*256+x*4,4);
                valid&=v==((z>=1&&z<=2)?42u:0xCAFEBABEu);
            }
            CHECK(valid,"multi-slice 3D mip float clear on R32Uint");
            printf("multi-slice 3D mip float clear on R32Uint: %s\n",valid?"PASS":"FAIL");
            mtl_tex_release(&t);
        }
    }
    {   // 3D RGB9E5Float (no ShaderWrite support) 8x8x4: clear depth planes 1..2
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99705};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_3D,.format=NVN_FORMAT_RGB9E5F,.width=8,.height=8,.depth=4,.levels=1,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,"3D RGB9E5 allocates");
        if(base) {
            for(int z=0;z<4;z++) {
                MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
                rp.colorAttachments[0].texture=base;rp.colorAttachments[0].depthPlane=z;rp.colorAttachments[0].level=0;
                rp.colorAttachments[0].loadAction=MTLLoadActionClear;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
                rp.colorAttachments[0].clearColor=MTLClearColorMake(0.25,0.5,1.0,1.0);
                id<MTLCommandBuffer> cb=[queue commandBuffer];[[cb renderCommandEncoderWithDescriptor:rp] endEncoding];[cb commit];[cb waitUntilCompleted];
            }
            res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
            state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
            uint64_t enc0=g_cm_enc;
            struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
            ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
            ops.clear=(p_clear_tex){.tex=&t,.is_uint=0,.mask=0x7,.r={0,0,1,8,8,2},.c={.f={1.0f,0.25f,0.5f,1.0f}}};
            ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
            mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
            CHECK(!mtl_last_commit_error(),"3D RGB9E5 clear completes");
            CHECK(g_cm_enc-enc0==1,"3D RGB9E5 uses 1 encoder");
            id<MTLBuffer> out=[g_dev newBufferWithLength:256*8*4 options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
            [en copyFromTexture:base sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,4) toBuffer:out destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8];
            [en endEncoding];[cb commit];[cb waitUntilCompleted];
            const uint8_t *raw=out.contents;
            uint32_t keep=0, cleared=0;
            memcpy(&keep,raw,4); memcpy(&cleared,raw+256*8,4);
            int valid=keep!=cleared;
            for(int z=0;z<4;z++)for(int y=0;y<8;y++)for(int x=0;x<8;x++) {
                uint32_t v=0; memcpy(&v,raw+z*256*8+y*256+x*4,4);
                valid&=v==((z>=1&&z<=2)?cleared:keep);
            }
            CHECK(valid,"multi-slice 3D RGB9E5Float clear");
            printf("multi-slice 3D RGB9E5Float clear: %s\n",valid?"PASS":"FAIL");
            mtl_tex_release(&t);
        }
    }
    {   // Partial-region 2D RGB9E5Float clear via clear_tex_tri / clr_pso (mask & mtl_pf_chmask == 0x7 must widen to WriteMaskAll)
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99707};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D,.format=NVN_FORMAT_RGB9E5F,.width=8,.height=8,.depth=1,.levels=1,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,"2D RGB9E5 allocates");
        if(base) {
            MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
            rp.colorAttachments[0].texture=base;rp.colorAttachments[0].level=0;
            rp.colorAttachments[0].loadAction=MTLLoadActionClear;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
            rp.colorAttachments[0].clearColor=MTLClearColorMake(0.25,0.5,1.0,1.0);
            id<MTLCommandBuffer> cb0=[queue commandBuffer];[[cb0 renderCommandEncoderWithDescriptor:rp] endEncoding];[cb0 commit];[cb0 waitUntilCompleted];
            res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
            state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
            struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
            ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
            ops.clear=(p_clear_tex){.tex=&t,.is_uint=0,.mask=0xf,.r={2,2,0,4,4,1},.c={.f={1.0f,0.25f,0.5f,1.0f}}};
            ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
            mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
            CHECK(!mtl_last_commit_error(),"partial-region 2D RGB9E5 clear completes");
            id<MTLBuffer> out=[g_dev newBufferWithLength:256*8 options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
            [en copyFromTexture:base sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:out destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8];
            [en endEncoding];[cb commit];[cb waitUntilCompleted];
            const uint8_t *raw=out.contents;
            uint32_t keep=0, cleared=0;
            memcpy(&keep,raw,4); memcpy(&cleared,raw+2*256+2*4,4);
            int valid=keep!=cleared;
            for(int y=0;y<8;y++)for(int x=0;x<8;x++) {
                uint32_t v=0; memcpy(&v,raw+y*256+x*4,4);
                int inside=x>=2&&x<6&&y>=2&&y<6;
                valid&=v==(inside?cleared:keep);
            }
            CHECK(valid,"partial-region 2D RGB9E5Float clear");
            printf("partial-region 2D RGB9E5Float clear: %s\n",valid?"PASS":"FAIL");
            mtl_tex_release(&t);
        }
    }
    {   // 2DArray Depth32Float_Stencil8 8x8x4: clear slices 1..2
        tex_t t={.magic=MAGIC('T','E','X',0),.serial=99706};
        t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D_ARRAY,.format=NVN_FORMAT_DEPTH32F_STENCIL8,.width=8,.height=8,.depth=4,.levels=1,.samples=1};
        MTLTextureDescriptor *d=tex_desc(&t,0); d.usage|=MTLTextureUsageRenderTarget;
        id<MTLTexture> base=[g_dev newTextureWithDescriptor:d]; CHECK(base!=nil,"2DArray D32S8 allocates");
        if(base) {
            for(int s=0;s<4;s++) {
                MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
                rp.depthAttachment.texture=base;rp.depthAttachment.slice=s;rp.depthAttachment.level=0;
                rp.depthAttachment.loadAction=MTLLoadActionClear;rp.depthAttachment.storeAction=MTLStoreActionStore;rp.depthAttachment.clearDepth=0.75;
                rp.stencilAttachment.texture=base;rp.stencilAttachment.slice=s;rp.stencilAttachment.level=0;
                rp.stencilAttachment.loadAction=MTLLoadActionClear;rp.stencilAttachment.storeAction=MTLStoreActionStore;rp.stencilAttachment.clearStencil=0xAA;
                id<MTLCommandBuffer> cb=[queue commandBuffer];[[cb renderCommandEncoderWithDescriptor:rp] endEncoding];[cb commit];[cb waitUntilCompleted];
            }
            res_add(base);mtl_tex_init(&t);serial_put(t.serial,base);
            state_reset();memset(&R,0,sizeof R);mtl_sub_begin();
            uint64_t enc0=g_cm_enc;
            struct { op_hdr head; p_clear_tex clear; op_hdr end; } ops={0};
            ops.head=(op_hdr){OP_CLEAR_TEX,sizeof(op_hdr)+sizeof(p_clear_tex)};
            ops.clear=(p_clear_tex){.tex=&t,.mask=0xf,.r={0,0,1,8,8,2},.c={.f={0.25f,0,0,0}}};
            ops.clear.c.u[1]=0x55;
            ops.end=(op_hdr){OP_END,sizeof(op_hdr)};
            mtl_exec((const uint8_t *)&ops);mtl_sub_commit();mtl_drain();
            CHECK(!mtl_last_commit_error(),"2DArray D32S8 clear completes");
            CHECK(g_cm_enc-enc0==1,"2DArray D32S8 uses 1 encoder");
            int valid=1;
            for(int s=0;s<4;s++) {
                id<MTLBuffer> db=[g_dev newBufferWithLength:256*8 options:MTLResourceStorageModeShared];
                id<MTLBuffer> sb=[g_dev newBufferWithLength:256*8 options:MTLResourceStorageModeShared];
                id<MTLCommandBuffer> cb=[queue commandBuffer];id<MTLBlitCommandEncoder> en=[cb blitCommandEncoder];
                [en copyFromTexture:base sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:db destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8 options:MTLBlitOptionDepthFromDepthStencil];
                [en copyFromTexture:base sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1) toBuffer:sb destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256*8 options:MTLBlitOptionStencilFromDepthStencil];
                [en endEncoding];[cb commit];[cb waitUntilCompleted];
                const uint8_t *dp=db.contents, *sp=sb.contents;
                float wd=(s>=1&&s<=2)?0.25f:0.75f; uint8_t ws=(s>=1&&s<=2)?0x55:0xAA;
                for(int y=0;y<8;y++)for(int x=0;x<8;x++) {
                    float dv=0; memcpy(&dv,dp+y*256+x*4,4);
                    valid&=dv==wd&&sp[y*256+x]==ws;
                }
            }
            CHECK(valid,"multi-slice 2DArray D32S8 clear");
            printf("multi-slice 2DArray D32S8 clear: %s\n",valid?"PASS":"FAIL");
            mtl_tex_release(&t);
        }
    }
    printf("texture clears: %d checks, %d failed\n",checks,failed);return failed!=0;
} }
