// Run the live NVN replay function on known plane data, without game assets.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

enum { W=128, H=104, RW=120, RH=100, CAP=131072 };

static int upload(id<MTLTexture> source, unsigned layer, unsigned level, unsigned width, unsigned height,
                  const float *depth, const uint8_t *stencil) {
    id<MTLBuffer> zd = [g_dev newBufferWithBytes:depth length:width*height*4 options:MTLResourceStorageModeShared];
    id<MTLBuffer> sb = [g_dev newBufferWithBytes:stencil length:width*height options:MTLResourceStorageModeShared];
    if (!zd || !sb) return 0;
    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
    MTLSize ext = MTLSizeMake(width,height,1);
    MTLOrigin origin = MTLOriginMake(0,0,0);
    [bl copyFromBuffer:zd sourceOffset:0 sourceBytesPerRow:width*4 sourceBytesPerImage:0 sourceSize:ext
              toTexture:source destinationSlice:layer destinationLevel:level destinationOrigin:origin options:MTLBlitOptionDepthFromDepthStencil];
    [bl copyFromBuffer:sb sourceOffset:0 sourceBytesPerRow:width sourceBytesPerImage:0 sourceSize:ext
              toTexture:source destinationSlice:layer destinationLevel:level destinationOrigin:origin options:MTLBlitOptionStencilFromDepthStencil];
    [bl endEncoding]; [cb commit]; [cb waitUntilCompleted];
    return cb.status == MTLCommandBufferStatusCompleted;
}

static int check_case(const char *name, unsigned row, unsigned image, unsigned offset, unsigned slices, int stencil_view, int mirror) {
    unsigned level = slices == 2, layer = slices == 2, width = W, height = H;
    tex_t texture = {.magic=MAGIC('T','E','X',0), .serial=99501+offset+slices,
                     .d={.target=slices==2 ? NVN_TEXTURE_TARGET_2D_ARRAY : NVN_TEXTURE_TARGET_2D,
                         .format=NVN_FORMAT_DEPTH24_STENCIL8, .width=width<<level,.height=height<<level,
                         .depth=slices==2 ? 3 : 1,.levels=level+1,.samples=1}};
    nvn_tex_layout(&texture.d,&texture.L);
    mtl_tex_init(&texture);
    id<MTLTexture> source = tex_mtl(&texture);
    mtl_drain();
    if (!source) return 1;
    const float depths[] = {0, nextafterf(0x1p-25f,0), 0x1p-25f, nextafterf(0x1p-25f,1),
                            0.25f, nextafterf(0.5f,0), 0.5f, nextafterf(0.5f,1),
                            0.75f, nextafterf(1,0), 1, 0x1.234568p-4f};
    float z[W*H]; uint8_t s[W*H];
    uint8_t expected[CAP]; memset(expected,0xa5,sizeof expected);
    for (unsigned slice=0;slice<slices;slice++) {
        for (unsigned y=0;y<height;y++) for (unsigned x=0;x<width;x++) {
            // First two rows isolate stencil and depth; later rows mix both.
            unsigned cell = y * width + x;
            z[cell] = y == 2 ? 0.75f : depths[(x + y + slice) % (sizeof depths/sizeof *depths)];
            s[cell] = y == 3 ? 0xe5 : (uint8_t)(x + 113*y + 79*slice);
        }
        if (!upload(source, layer+slice, level, width, height, z, s)) return 1;
        for (unsigned y=0;y<RH;y++) for (unsigned x=0;x<RW;x++) {
            unsigned cell=(y+2)*width+x+3;
            uint32_t depth=(uint32_t)nearbyint((double)z[cell]*16777215.0);
            uint32_t value=(depth<<8)|s[cell];
            memcpy(expected+offset+slice*image+y*row+x*4,&value,4);
        }
    }
    uint8_t *dst=mmap(NULL,CAP,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    uint8_t *witness=mmap(NULL,CAP,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    if (dst==MAP_FAILED || witness==MAP_FAILED) return 1;
    memset(dst,0xa5,CAP);
    memset(witness,0x5a,CAP);
    mtl_pool_add(dst,CAP);
    mtl_pool_add(witness,CAP);
    struct {
        union { p_copy_b2t cp; uint8_t bytes[COPY_STRIDES_OFF]; };
        p_copy_strides stride;
    } record={.cp={.src=(uint64_t)(dst+offset),.tex=&texture,.has_view=1,
                   .view={.set_format=1,.format=NVN_FORMAT_DEPTH24_STENCIL8,
                          .set_dsmode=stencil_view,.dsmode=stencil_view ? NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL : NVN_TEXTURE_DEPTH_STENCIL_MODE_DEPTH,
                           .set_levels=1,.base_level=level,.set_layers=1,.min_layer=layer},
                   .r={.xoffset=3,.yoffset=2,.width=RW,.height=RH,.depth=slices}},
              .stride={.row=row,.image=image}};
    // Defer a real colour attachment mirror into the middle of the packed-copy destination.
    // A late mirror drain would overwrite copied words even if the packer itself is correct.
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = dst, .size = CAP,
                   .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    tex_t colour = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99601, .pool = &pool, .off = 0x2000, .mem = dst + 0x2000,
                    .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8,
                          .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 1}};
    mtl_sub_begin();
    int mirror_ok = 1;
    if (mirror) {
        nvn_tex_layout(&colour.d, &colour.L);
        nvn_dirty_add_range(dst, CAP);
        mtl_tex_init(&colour);
        state_reset();
        memset(&R, 0, sizeof R);
        R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &colour;
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1, 0, 1, 1);
        mirror_ok = rp_begin() != nil;
        rp_end();
        mirror_ok &= colour.off + colour.L.size <= image && g_nrtmd == 1 &&
                     rtmd_hits_range((uint64_t)dst, (uint64_t)dst + image);
    }
    uint64_t mirror_stores = g_gsb_stores;
    copy_t2b(&record.cp,(uint32_t)(8+sizeof record));
    if (mirror) {
        mirror_ok &= g_nrtmd == 0 && g_gsb_stores == mirror_stores + 1;
        printf("overlap fixture: %s\n", mirror_ok ? "pending mirror drained at copy" : "mirror hazard check failed");
    }
    sub_copy((uint64_t)dst,(uint64_t)witness,CAP,1);
    int finished=mtl_wait(mtl_sub_commit(),5000000000ull) && !mtl_last_commit_error();
    int failures=0, visibility=0;
    for (unsigned i=0;i<CAP;i++) {
        failures += dst[i]!=expected[i];
        visibility += witness[i]!=dst[i];
    }
    uint32_t want, got;
    memcpy(&want,expected+offset,4); memcpy(&got,dst+offset,4);
    printf("%s: %s, wrong bytes=%d, later GPU read mismatches=%d, first expected=%08x actual=%08x\n",
           name, finished && !failures && !visibility ? "PASS" : "FAIL", failures, visibility,want,got);
    if (mirror) {
        mtl_tex_release(&colour);
        mtl_alias_drop_pool(&pool);
        nvn_dirty_remove_range(dst);
    }
    mtl_tex_release(&texture);
    mtl_pool_del(witness); mtl_pool_del(dst);
    munmap(witness,CAP); munmap(dst,CAP);
    return !finished || !mirror_ok || failures || visibility;
}

int main(void) { @autoreleasepool {
    mtl_init();
    int failed=check_case("tight 480-byte rows",480,48000,0,1,0,0);
    failed|=check_case("tight 480-byte rows, stencil sampling view",480,48000,0,1,1,0);
    failed|=check_case("overlapping mirror and stencil view",480,48000,0,1,1,1);
    failed|=check_case("unaligned offset and row padding",487,48709,3,1,0,0);
    failed|=check_case("mip 1, array slices 1-2, image padding",492,49319,16,2,0,0);
    printf("deferred encoding requested=%d worker started=%d\n", rec_on(), g_rb_started);
    return !!(failed || (rec_on() != g_rb_started));
} }
