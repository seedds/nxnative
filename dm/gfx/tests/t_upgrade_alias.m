// A usage upgrade replaces one shared image, including every serial naming it. Buffer textures share one view by storage, made with every usage they can take, so neither an image
// write nor a format view rebuilds it, and texture objects made again every frame over the same range add nothing to the residency set (GitHub issues #1061 and #2423).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static void borrowed_texture_retirement(void) {
    enum { WIDTH = 8, HEIGHT = 4, ROW_BYTES = WIDTH * sizeof(uint32_t) };
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99299};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = WIDTH, .height = HEIGHT, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    uint32_t pixels[WIDTH * HEIGHT]; for (int i = 0; i < WIDTH * HEIGHT; i++) pixels[i] = 0x44332211u;
    MTLSize size = MTLSizeMake(WIDTH, HEIGHT, 1);
    MTLOrigin origin = MTLOriginMake(0, 0, 0);
    id<MTLBuffer> src = [g_dev newBufferWithBytes:pixels length:sizeof pixels options:MTLResourceStorageModeShared]; res_add(src);
    id<MTLBuffer> dst = [g_dev newBufferWithLength:sizeof pixels options:MTLResourceStorageModeShared]; res_add(dst);
    __weak id retired = nil;
    mtl_sub_begin(); mtl_tex_init(&t);
    @autoreleasepool {
        void *ref = tex_mtl_replay_ref(&t);
        retired = (__bridge id)ref;
        enc_b_copy_buffer_texture(blit(), src, 0, ROW_BYTES, sizeof pixels, size, (__bridge id)ref, 0, 0, origin);
        id<MTLTexture> next = tex_upgrade_pfv(&t, (__bridge id)ref, MTLPixelFormatR32Uint);
        CHECK(next && (__bridge void *)next != ref, "the serial now owns a different texture");
    }
    @autoreleasepool {
        id<MTLTexture> texture = retired;
        CHECK(texture && [g_res_objects containsObject:texture], "the retired texture stays resident before commit");
        if (texture) enc_b_copy_texture_buffer(blit(), texture, 0, 0, origin, size, dst, 0, ROW_BYTES, sizeof pixels);
    }
    mtl_sub_commit(); mtl_drain();
    CHECK(!memcmp(dst.contents, pixels, sizeof pixels), "the GPU reads the retired texture through the replay fence");
    mtl_tex_release(&t);
}
static void packaged_texture_views_follow_upgrade(void) {
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99298};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 4, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    vc_key key = {.pf = MTLPixelFormatRGBA8Unorm, .nl = 1, .ns = 1, .tt = MTLTextureType2D};

    mtl_sub_begin();
    mtl_tex_init(&t);
    NvPkg *pkg = [NvPkg new];
    pkg->tex = [g_dev newTextureWithDescriptor:tex_desc(&t, 1)];
    id<MTLTexture> old = pkg->tex;
    res_add(old);
    tex_put(t.serial, pkg);
    id<MTLTexture> view = [old newTextureViewWithPixelFormat:old.pixelFormat];
    CHECK(view && vc_put_registered(old, t.pool, &key, view, pkg), "the package caches a view of its uploaded texture");

    id<MTLTexture> upgraded = tex_upgrade(&t, old, MTLTextureUsageRenderTarget, old.pixelFormat);
    NvPkg *owner = nil;
    CHECK(upgraded != old && pkg->tex == upgraded, "the usage upgrade replaces the package's backing");
    CHECK(!vc_get_registered(upgraded, &key, t.serial, &owner) && owner == pkg, "the registered view of the retired backing is invalidated");
    mtl_sub_commit();
    mtl_drain();
    mtl_tex_release(&t);
}
static void cube_mips_share_array_storage(void) {
    tex_t cube = {.magic = MAGIC('T','E','X',0), .serial = 99296, .off = 0x8000};
    cube.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_CUBEMAP, .format = NVN_FORMAT_RGBA16F, .width = 8, .height = 8, .depth = 1, .levels = 2, .samples = 1};
    nvn_tex_layout(&cube.d, &cube.L);
    tex_t array = cube;
    array.serial++; array.d.target = NVN_TEXTURE_TARGET_2D_ARRAY; array.d.depth = 6;
    nvn_tex_layout(&array.d, &array.L);
    mtl_sub_begin(); mtl_tex_init(&cube); mtl_tex_init(&array);
    id<MTLTexture> base = tex_mtl(&array);
    CHECK(base && tex_mtl(&cube) == base, "a cube and an array over its six faces share their backing");
    view_t face_mips = {.set_levels = 1, .base_level = 1, .nlevels = 1};
    mtl_reg_tex(949, &cube, &face_mips);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> view = tex_by_id(949);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(view && view.textureType == MTLTextureTypeCube && view.parentTexture == base && view.parentRelativeLevel == 1, "the sampling view stays a cubemap at mip 1");
    uint64_t pixels[16]; for (unsigned i = 0; i < 16; i++) pixels[i] = 0x3c003c003c003c00ull + i;
    id<MTLBuffer> src = [g_dev newBufferWithBytes:pixels length:sizeof pixels options:MTLResourceStorageModeShared];
    id<MTLBuffer> dst = [g_dev newBufferWithLength:sizeof pixels options:MTLResourceStorageModeShared];
    res_add(src); res_add(dst);
    MTLSize size = MTLSizeMake(4, 4, 1);
    MTLOrigin origin = MTLOriginMake(0, 0, 0);
    enc_b_copy_buffer_texture(blit(), src, 0, 32, sizeof pixels, size, base, 4, 1, origin);
    enc_b_copy_texture_buffer(blit(), view, 4, 0, origin, size, dst, 0, 32, sizeof pixels);
    mtl_sub_commit(); mtl_drain();
    CHECK(!memcmp(dst.contents, pixels, sizeof pixels), "a GPU write through the array reaches face 4 of the cubemap's smaller mip");
    mtl_reg_tex(949, NULL, NULL);
    mtl_tex_release(&cube); mtl_tex_release(&array);
}
int main(void) { @autoreleasepool {
    setenv("DM_TBUF_ALIGN", "16", 1);   // every Mac viewed at the M4 Pro's alignment (tbuf_align reads it once): the buffer texture below is 2 R32 elements past a boundary
    mtl_init(); borrowed_texture_retirement(); packaged_texture_views_follow_upgrade(); cube_mips_share_array_storage(); mtl_sub_begin();
    tex_t a = {.magic=MAGIC('T','E','X',0), .serial=99301};
    a.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    nvn_tex_layout(&a.d, &a.L); tex_t b = a, ghost = a;
    b.serial++; ghost.serial += 2;
    mtl_tex_init(&a); mtl_tex_init(&b);
    id<MTLTexture> old = tex_mtl(&a);
    CHECK(tex_mtl(&b) == old && tex_mtl(&ghost) == old, "live and finalized serials initially share storage");
    tex_t image = a; image.serial += 3; image.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; mtl_tex_init(&image);
    CHECK(tex_mtl(&image) == old, "an IMAGE sampling descriptor shares storage without a usage change");
    mtl_reg_tex(950, &image, NULL); S.img[5][0] = 950;
    NvShader *writer = [NvShader new]; writer->rf.nb = 1; writer->rf.b[0] = (nvn_rbind){.kind=NVN_RB_IMG, .rw=1};
    NvProg *program = [NvProg new]; program->sh[5] = writer; image_prepare(program, 1u << 5);
    old = tex_mtl(&image);
    CHECK(old.usage & MTLTextureUsageShaderWrite, "IMAGE descriptor adds shader-write usage");
    CHECK(tex_mtl(&a) == old && tex_mtl(&b) == old && tex_mtl(&ghost) == old, "IMAGE usage does not split storage across existing descriptors");
    // Exercise replacement at the hash table's growth threshold: reinserting while iterating would resize and reshuffle it.
    uint64_t extra = 99400;
    os_unfair_lock_lock(&g_smu); own_stats st = own_stats_locked(); os_unfair_lock_unlock(&g_smu);
    while ((st.live + 1) * 4 <= st.live_cap * 3) { tex_put((1ull << 62) + extra, old); extra++; os_unfair_lock_lock(&g_smu); st = own_stats_locked(); os_unfair_lock_unlock(&g_smu); }   // live entries (external serials), counted as the owner counts them
    uint32_t capacity = st.live_cap, count = st.live;
    id<MTLTexture> upgraded = tex_upgrade_pfv(&a, old, MTLPixelFormatR32Uint);
    CHECK(upgraded && upgraded != old, "usage upgrade creates a replacement");
    os_unfair_lock_lock(&g_smu); st = own_stats_locked(); os_unfair_lock_unlock(&g_smu);
    CHECK(st.live_cap == capacity && st.live == count, "replacement does not grow or reshape the serial table");
    int all = 1; for (uint64_t serial = 99400; serial < extra; serial++) all &= tex_get((1ull << 62) + serial) == upgraded;
    CHECK(all, "every shared serial at the growth threshold sees the replacement");
    CHECK(tex_get(b.serial) == upgraded, "other live serial sees the replacement");
    CHECK(tex_get(ghost.serial) == upgraded, "finalized serial sees the replacement");
    os_unfair_lock_lock(&g_smu); int moved = !own_shared_locked(old) && own_shared_locked(upgraded); os_unfair_lock_unlock(&g_smu);
    CHECK(moved, "sharing membership follows the replacement");
    uint32_t pixels[16]; for (int i = 0; i < 16; i++) pixels[i] = 0x44332211u;
    id<MTLBuffer> src = [g_dev newBufferWithBytes:pixels length:sizeof pixels options:MTLResourceStorageModeShared]; res_add(src);
    id<MTL4ComputeCommandEncoder> encoder = blit();
    enc_b_copy_buffer_texture(encoder, src, 0, 16, sizeof pixels, MTLSizeMake(4,4,1), upgraded, 0, 0, MTLOriginMake(0,0,0));
    for (int j = 0; j < 2; j++) {
        id<MTLTexture> texture = tex_mtl(j ? &ghost : &b);
        id<MTLBuffer> dst = [g_dev newBufferWithLength:sizeof pixels options:MTLResourceStorageModeShared]; res_add(dst);
        encoder = blit(); enc_b_copy_texture_buffer(encoder, texture, 0, 0, MTLOriginMake(0,0,0), MTLSizeMake(4,4,1), dst, 0, 16, sizeof pixels);
        mtl_sub_commit(); mtl_drain();
        CHECK(!memcmp(dst.contents, pixels, sizeof pixels), "other serial reads every GPU-written pixel after upgrade");
        if (!j) mtl_sub_begin();
    }
    CHECK(![g_res_objects containsObject:old], "retired base is removed from the residency set after GPU completion");
    {   // Buffer textures (TARGET_BUFFER), 16 R32I elements at pool offset 0x108: 8 bytes past a 16-byte boundary, so the view starts 2 elements before them (tbuf_lead)
        enum { POOL = 65536, OFF = 0x108, W = 16 };
        uint8_t *mem; if (posix_memalign((void **)&mem, (size_t)getpagesize(), POOL)) abort();
        memset(mem, 0xEE, POOL); mtl_pool_add(mem, POOL);
        pool_t pool = {.magic = MAGIC('P','O','O','L'), .mem = mem, .size = POOL, .flags = 0x24};
        mtl_sub_begin();
        tex_t ta = {.magic = MAGIC('T','E','X',0), .serial = 99601, .pool = &pool, .off = OFF, .mem = mem + OFF};
        ta.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_BUFFER, .format = NVN_FORMAT_R32I, .width = W, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&ta.d, &ta.L);
        tex_t tb = ta, tghost = ta, timage = ta; tb.serial = 99602; tghost.serial = 99603; timage.serial = 99604; timage.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
        mtl_tex_init(&ta); mtl_tex_init(&tb); mtl_tex_init(&timage);
        id<MTLTexture> view = tex_mtl(&ta);
        CHECK(view && view.textureType == MTLTextureTypeTextureBuffer && view.bufferOffset == OFF - 8 && view.width == W + 2, "a buffer texture's view starts at the boundary below it, 2 elements wider");
        CHECK((view.usage & (MTLTextureUsageShaderWrite | MTLTextureUsagePixelFormatView)) == (MTLTextureUsageShaderWrite | MTLTextureUsagePixelFormatView) && tex_atomic_capable(view),
              "one made without IMAGE takes image writes, atomics and format views");
        CHECK(tex_mtl(&tb) == view && tex_mtl(&tghost) == view && tex_mtl(&timage) == view, "live, finalized and IMAGE objects over the same range share its view");
        mtl_reg_tex(961, &ta, NULL); mtl_reg_image(962, &timage, NULL);
        void *rv = NULL; tex_fast_rid(961, &rv);
        os_unfair_lock_lock(&g_rmu); uint32_t l1 = tbuf_lead(961, view), l2 = tbuf_lead(962, view); os_unfair_lock_unlock(&g_rmu);
        CHECK((__bridge id)rv == view && l1 == 2 && l2 == 2, "each registered ID of the shared view moves its coordinates by the same 2 elements");
        uint64_t ups = g_pfv_upgrades; S.img[5][0] = 962;
        writer->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .dtt = MTLTextureTypeTextureBuffer, .dpf = NVN_DPF_SINT, .rw = 1, .atom = 1};
        program->c_img = 0; image_prepare(program, 1u << 5);
        CHECK(g_pfv_upgrades == ups && tex_mtl(&timage) == view && tex_mtl(&ta) == view, "an atomic image write through the IMAGE object rebuilds nothing");
        id<MTLTexture> uview = [view newTextureViewWithPixelFormat:MTLPixelFormatR32Uint];
        CHECK(uview && uview.textureType == MTLTextureTypeTextureBuffer, "an R32UI view of it needs no upgrade");
        // Unreal's transient buffer textures: a new object over the same range every frame, released after use
        NSUInteger resident = g_res_objects.allObjects.count; int same = 1;
        for (uint64_t i = 0; i < 64; i++) { tex_t tn = ta; tn.serial = 99700 + i; mtl_tex_init(&tn); same &= tex_mtl(&tn) == view; mtl_tex_release(&tn); }
        CHECK(same && g_res_objects.allObjects.count == resident, "64 objects made again over the same range share the view and add nothing to the residency set");
        tex_t wide = ta; wide.serial = 99605; wide.d.width = W * 2; nvn_tex_layout(&wide.d, &wide.L); mtl_tex_init(&wide);
        id<MTLTexture> wv = tex_mtl(&wide);
        CHECK(wv && wv != view && wv.width == 2 * W + 2 && tex_mtl(&ta) == view, "another width over the same range is a view of its own, and the first stays while live objects hold it");
        tex_t bgra = ta; bgra.serial = 99606; bgra.off = 0x400; bgra.mem = mem + 0x400; bgra.d.format = NVN_FORMAT_BGRA8; nvn_tex_layout(&bgra.d, &bgra.L); mtl_tex_init(&bgra);
        id<MTLTexture> bv = tex_mtl(&bgra);
        CHECK(bv && !(bv.usage & MTLTextureUsageShaderWrite), "a BGRA8 view is made without the write usage Metal refuses it");
        mtl_sub_commit(); mtl_drain();
        // A GPU write through the R32UI view, each element at its coordinate moved by the lead, lands in the pool; another object's view reads it back
        NSError *error = nil;
        const char *msl = "#include <metal_stdlib>\nusing namespace metal;\n"
            "kernel void put(texture_buffer<uint, access::write> t [[texture(0)]], uint i [[thread_position_in_grid]]) { t.write(uint4(0x11223300u + i, 0, 0, 0), i + 2); }\n"
            "kernel void get(texture_buffer<int> t [[texture(0)]], device uint *o [[buffer(0)]], uint i [[thread_position_in_grid]]) { o[i] = uint(t.read(i + 2).x); }\n";
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(msl) options:nil error:&error];
        id<MTLComputePipelineState> pput = [g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"put"] error:&error];
        id<MTLComputePipelineState> pget = [g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"get"] error:&error];
        CHECK(pput && pget, "buffer-texture kernels compiled");
        id<MTLCommandQueue> q = [g_dev newCommandQueue];
        id<MTLBuffer> out = [g_dev newBufferWithLength:W * 4 options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cmd = [q commandBuffer]; id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
        [enc setComputePipelineState:pput]; [enc setTexture:uview atIndex:0]; [enc dispatchThreads:MTLSizeMake(W, 1, 1) threadsPerThreadgroup:MTLSizeMake(W, 1, 1)];
        [enc setComputePipelineState:pget]; [enc setTexture:tex_mtl(&tghost) atIndex:0]; [enc setBuffer:out offset:0 atIndex:0]; [enc dispatchThreads:MTLSizeMake(W, 1, 1) threadsPerThreadgroup:MTLSizeMake(W, 1, 1)];
        [enc endEncoding]; [cmd commit]; [cmd waitUntilCompleted];
        uint32_t want[W]; for (uint32_t i = 0; i < W; i++) want[i] = 0x11223300u + i;
        CHECK(cmd.status == MTLCommandBufferStatusCompleted && !memcmp(mem + OFF, want, sizeof want), "a write through the shared view lands on the texture's own elements in the pool");
        CHECK(!memcmp(out.contents, want, sizeof want), "a finalized object's view reads them back");
        CHECK(mem[OFF - 1] == 0xEE && mem[OFF + W * 4] == 0xEE, "nothing around them is written");
        mtl_tex_release(&ta); mtl_tex_release(&tb); mtl_tex_release(&timage); mtl_tex_release(&wide); mtl_tex_release(&bgra);
        mtl_alias_drop_pool(&pool); mtl_pool_del(mem);
    }
    {   // Alias-shared COMPRESSIBLE descriptors and retired descriptors over taken-over storage in bindless pools
        enum { POOL = 262144 };
        uint8_t *mem; if (posix_memalign((void **)&mem, (size_t)getpagesize(), POOL)) abort();
        memset(mem, 0, POOL); mtl_pool_add(mem, POOL);
        pool_t tpool = {.magic = MAGIC('P','O','O','L'), .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, .mem = mem, .size = POOL};
        mtl_sub_begin();

        // 1. A COMPRESSIBLE target written under one serial (in g_alias) resolves in pool_gpu for another serial or sRGB twin over the same storage,
        //    while an unwritten COMPRESSIBLE descriptor at another offset stays on the dummy.
        tex_t v0 = a, v0_dup = a, v0_srgb = a, v_unwritten = a;
        v0.pool = v0_dup.pool = v0_srgb.pool = v_unwritten.pool = &tpool;
        v0.off = v0_dup.off = v0_srgb.off = 0; v0.mem = v0_dup.mem = v0_srgb.mem = mem;
        v_unwritten.off = 0x10000; v_unwritten.mem = mem + 0x10000;
        v0.d.flags = v0_dup.d.flags = v0_srgb.d.flags = v_unwritten.d.flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE;
        v0.d.width = v0_dup.d.width = v0_srgb.d.width = v_unwritten.d.width = 16;
        v0.d.height = v0_dup.d.height = v0_srgb.d.height = v_unwritten.d.height = 16;
        v0_srgb.d.format = NVN_FORMAT_RGBA8_SRGB;
        nvn_tex_layout(&v0.d, &v0.L); v0_dup.L = v0.L; nvn_tex_layout(&v0_srgb.d, &v0_srgb.L); nvn_tex_layout(&v_unwritten.d, &v_unwritten.L);
        v0.serial = 99801; v0_dup.serial = 99802; v0_srgb.serial = 99803; v_unwritten.serial = 99804;
        mtl_tex_init(&v0); mtl_tex_init(&v0_dup); mtl_tex_init(&v0_srgb); mtl_tex_init(&v_unwritten);
        id<MTLTexture> vt0 = tex_mtl(&v0);
        CHECK(vt0 != nil, "compressible target created and published in g_alias");
        CHECK(!pool_unwritten_target(&v0_dup) && !pool_unwritten_target(&v0_srgb), "compressible descriptors backed by g_alias (exact or sRGB twin) are not treated as unwritten");
        CHECK(pool_unwritten_target(&v_unwritten), "an unwritten compressible descriptor with no alias stays unwritten");
        mtl_reg_tex(963, &v0_dup, NULL); mtl_reg_tex(964, &v0_srgb, NULL); mtl_reg_tex(965, &v_unwritten, NULL);
        os_unfair_lock_lock(&g_rmu);
        __unsafe_unretained id<MTLBuffer> pbuf = nil;
        uint64_t gpu = pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &pbuf);
        uint32_t pn = pbuf ? *(const uint32_t *)pbuf.contents : 0;
        const uint64_t *pe = pbuf ? (const uint64_t *)((const uint8_t *)pbuf.contents + DMSH_POOL_HEAD) : NULL;
        uint64_t dummy = pe ? pe[pn] : 0;
        CHECK(gpu != 0 && pe && pe[963] != dummy && pe[964] != dummy && pe[965] == dummy, "pool_gpu binds alias-backed compressible descriptors (exact and sRGB twin) and leaves unwritten ones dummy");
        CHECK(tex_by_id(963) == vt0 && tex_by_id(964).parentTexture == vt0, "resolved bindless descriptors share the existing g_alias texture without new allocations");
        os_unfair_lock_unlock(&g_rmu);

        // 2. A retired non-COMPRESSIBLE descriptor whose storage is taken over by another description in g_alias must not allocate a fresh zeroed texture or evict the replacement.
        tex_t r1 = a, r2 = a;
        r1.pool = r2.pool = &tpool; r1.off = r2.off = 0x20000; r1.mem = r2.mem = mem + 0x20000;
        r2.d.width = 2; r2.d.height = 2; nvn_tex_layout(&r2.d, &r2.L);
        r1.serial = 99811; r2.serial = 99812;
        mtl_tex_init(&r1); mtl_tex_init(&r2);
        id<MTLTexture> r1_tex = tex_mtl(&r1);
        CHECK(r1_tex != nil, "initial non-compressible pool texture created");
        mtl_reg_tex(966, &r1, NULL); mtl_reg_tex(967, &r2, NULL);
        mtl_tex_release(&r1); mtl_tex_release(&r2);
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        tex_t rep = r1; rep.serial = 99813; rep.d.width = 8; rep.d.height = 8; nvn_tex_layout(&rep.d, &rep.L);
        mtl_tex_init(&rep);
        id<MTLTexture> rep_tex = tex_mtl(&rep);
        os_unfair_lock_lock(&g_smu); int rep_ok = !own_shared_locked(r1_tex) && own_shared_locked(rep_tex); os_unfair_lock_unlock(&g_smu);
        CHECK(rep_tex != nil && rep_tex != r1_tex && rep_ok, "replacement texture takes over storage from the retired one");
        os_unfair_lock_lock(&g_rmu);
        uint64_t spent_before = g_walk_spent;
        gpu = pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &pbuf);
        pn = pbuf ? *(const uint32_t *)pbuf.contents : 0;
        pe = pbuf ? (const uint64_t *)((const uint8_t *)pbuf.contents + DMSH_POOL_HEAD) : NULL;
        dummy = pe ? pe[pn] : 0;
        CHECK(gpu != 0 && pe && pe[967] == dummy && g_walk_spent == spent_before, "pool_gpu leaves retired taken-over descriptor dummy without spending walk budget");
        CHECK(tex_by_id(967) == nil && !g_treg[967].view && !tex_get(r2.serial), "tex_by_id on retired taken-over descriptor returns nil without allocating or ghosting");
        os_unfair_lock_unlock(&g_rmu);
        os_unfair_lock_lock(&g_smu); int still_rep = own_shared_locked(rep_tex); os_unfair_lock_unlock(&g_smu);
        CHECK(still_rep, "retired descriptor lookup does not evict the live replacement from g_alias");

        // If an exact-matching description later reclaims the storage in g_alias, the retired ID can resolve to it again (not permanently marked gone).
        mtl_tex_release(&rep);
        atomic_fetch_add(&g_cur_frame, ALIAS_IDLE);
        tex_t r2_new = r2; r2_new.serial = 99814; mtl_tex_init(&r2_new);
        id<MTLTexture> r2_new_tex = tex_mtl(&r2_new);
        os_unfair_lock_lock(&g_rmu);
        CHECK(r2_new_tex != nil && tex_by_id(967) == r2_new_tex, "retired ID resolves again once a matching description owns the storage");
        os_unfair_lock_unlock(&g_rmu);

        mtl_tex_release(&v0); mtl_tex_release(&v0_dup); mtl_tex_release(&v0_srgb); mtl_tex_release(&v_unwritten); mtl_tex_release(&r2_new);
        mtl_alias_drop_pool(&tpool); mtl_pool_del(mem);
        mtl_sub_commit(); mtl_drain();
        free(mem);
    }
    printf("texture upgrade aliases: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
