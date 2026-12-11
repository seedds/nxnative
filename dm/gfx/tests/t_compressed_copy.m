// GPU copies to compressed IMAGE textures keep guest storage coherent.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static void finish(void) {
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
}
// A compressed IMAGE texture still takes CPU uploads. A later pool chunk must
// preserve a GPU copy into it, including the bytes mirrored into guest storage.
static void compressed_copy_chunk_case(int image_flag) {
    size_t len=1ull<<30, n=65536;
    uint8_t *mem=mmap(NULL,len,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    uint8_t *src=mmap(NULL,131072,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);
    CHECK(mem!=MAP_FAILED && src!=MAP_FAILED,"fixture allocation");
    pool_t pool; pool_builder_t pb={.mem=mem,.size=len,.flags=0x22};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool*)&pool,(NVNmemoryPoolBuilder*)&pb),"pool initialized");
    mtl_pool_add(src,131072);
    tex_t t={.magic=MAGIC('T','E','X',0),.pool=&pool,.mem=mem+(64<<20),.off=64<<20,.serial=99000+image_flag};
    t.d=(nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D,.format=0x44,.width=256,.height=256,.depth=1,.levels=1,.samples=1,.flags=image_flag?NVN_TEXTURE_FLAGS_IMAGE:0};
    nvn_tex_layout(&t.d,&t.L); memset(t.mem,0x33,t.L.size);
    for(size_t i=0;i<n;i++) src[i]=(uint8_t)(i*13+7);
    mtl_tex_init(&t); mtl_sub_begin(); tex_mtl(&t); finish();
    p_copy_b2t cp={.src=(uint64_t)src,.tex=&t,.r={.width=256,.height=256,.depth=1}};
    mtl_sub_begin(); copy_b2t(&cp,COPY_STRIDES_OFF); finish();
    mtl_sub_begin(); id<MTLTexture> mt=tex_mtl(&t); finish();
    id<MTLBuffer> out=[g_dev newBufferWithLength:n options:MTLResourceStorageModeShared];res_add(out);
    mtl_sub_begin();enc_b_copy_texture_buffer(blit(),mt,0,0,MTLOriginMake(0,0,0),MTLSizeMake(256,256,1),out,0,1024,n);finish();
    CHECK(!memcmp(out.contents,src,n),"GPU copy correct before new chunk");
    uint8_t *linear=malloc(n);
    CHECK(!nvn_deswizzle(&t.d,0,0,t.mem,linear,1024),"guest storage deswizzles");
    CHECK(!memcmp(linear,src,n),"compressed GPU copy is mirrored into guest storage"); free(linear);
    void *buf;uint64_t off,gpu; CHECK(mtl_gpu_addr((uint64_t)t.mem,4096,&buf,&off,&gpu),"chunk created across protected texture");
    mtl_sub_begin();mt=tex_mtl(&t);finish();
    mtl_sub_begin();enc_b_copy_texture_buffer(blit(),mt,0,0,MTLOriginMake(0,0,0),MTLSizeMake(256,256,1),out,0,1024,n);finish();
    CHECK(!memcmp(out.contents,src,n),"GPU copy preserved after new chunk");
    mtl_tex_release(&t); res_remove(out); mtl_pool_del(src);
    h_nvnMemoryPoolFinalize((NVNmemoryPool*)&pool); mtl_drain();
    munmap(src,131072); munmap(mem,len);
}

typedef struct {
    union { p_copy_b2t cp; uint8_t pad[COPY_STRIDES_OFF]; };
    p_copy_strides st;
} copy_rec_st;

// Misaligned source/destination buffer offsets and strides across compressed and uncompressed formats.
static void unaligned_copy_cases(void) {
    size_t plen = 1 << 20, blen = 256 << 10;
    uint8_t *mem = mmap(NULL, plen, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANON, -1, 0);
    uint8_t *buf = mmap(NULL, blen, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANON, -1, 0);
    uint8_t *dst = mmap(NULL, blen, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED && buf != MAP_FAILED && dst != MAP_FAILED, "unaligned fixture allocation");
    pool_t pool; pool_builder_t pb = {.mem = mem, .size = plen, .flags = 0x22};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool*)&pool, (NVNmemoryPoolBuilder*)&pb), "unaligned pool initialized");
    mtl_pool_add(buf, blen); mtl_pool_add(dst, blen);
    for (size_t i = 0; i < blen; i++) buf[i] = (uint8_t)((i * 37 + 11) ^ (i >> 5));

    // 1. A Hat in Time case: 256x256 BC1 (0x42, bpb=8) at +2 and +4 mod 8, plus storage mirroring and T2B at +2.
    size_t bc1_offs[] = {2, 4};
    for (int k = 0; k < 2; k++) {
        size_t off = bc1_offs[k], n = 32768;
        tex_t t = {.magic = MAGIC('T','E','X',0), .pool = &pool, .mem = mem + (64 << 10) * (size_t)(k + 1), .off = (64 << 10) * (size_t)(k + 1), .serial = 99100 + k};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = 0x42, .width = 256, .height = 256, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&t.d, &t.L); memset(t.mem, 0x55, t.L.size);
        mtl_tex_init(&t);
        p_copy_b2t cp = {.src = (uint64_t)(buf + off), .tex = &t, .r = {.width = 256, .height = 256, .depth = 1}};
        mtl_sub_begin(); copy_b2t(&cp, COPY_STRIDES_OFF); finish();
        id<MTLBuffer> out = [g_dev newBufferWithLength:n options:MTLResourceStorageModeShared]; res_add(out);
        mtl_sub_begin(); id<MTLTexture> mt = tex_mtl(&t);
        enc_b_copy_texture_buffer(blit(), mt, 0, 0, MTLOriginMake(0,0,0), MTLSizeMake(256,256,1), out, 0, 512, 0); finish();
        CHECK(!memcmp(out.contents, buf + off, n), k == 0 ? "BC1 256x256 copy_b2t at +2 exact" : "BC1 256x256 copy_b2t at +4 exact");
        uint8_t *lin = malloc(n);
        CHECK(!nvn_deswizzle(&t.d, 0, 0, t.mem, lin, 512) && !memcmp(lin, buf + off, n), "BC1 unaligned copy_b2t mirrors exact bytes to guest storage");
        free(lin);
        memset(dst, 0xA5, blen);
        p_copy_b2t rd = {.src = (uint64_t)(dst + off), .tex = &t, .r = {.width = 256, .height = 256, .depth = 1}};
        mtl_sub_begin(); copy_t2b(&rd, COPY_STRIDES_OFF); finish();
        CHECK(!memcmp(dst + off, buf + off, n), "BC1 256x256 copy_t2b to misaligned dst exact");
        CHECK(dst[off - 1] == 0xA5 && dst[off + n] == 0xA5, "BC1 copy_t2b preserves guard bytes");
        mtl_tex_release(&t); res_remove(out);
    }

    // 2. GPU command ordering: GPU copy writes misaligned BC3 (+8 mod 16) right before copy_b2t in the same submission.
    {
        size_t off = 8, n = 4096;
        uint8_t *alt = buf + 65536;
        for (size_t i = 0; i < n; i++) alt[i] = (uint8_t)(0xF0 ^ (i * 29 + 3));
        tex_t t = {.magic = MAGIC('T','E','X',0), .pool = &pool, .mem = mem + (256 << 10), .off = 256 << 10, .serial = 99110};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = 0x44, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&t.d, &t.L);
        mtl_tex_init(&t);
        p_copy_b2t cp = {.src = (uint64_t)(dst + off), .tex = &t, .r = {.width = 64, .height = 64, .depth = 1}};
        memset(dst + off, 0x11, n);
        mtl_sub_begin();
        mtl_sub_copy((uint64_t)alt, (uint64_t)(dst + off), n);
        copy_b2t(&cp, COPY_STRIDES_OFF);
        finish();
        id<MTLBuffer> out = [g_dev newBufferWithLength:n options:MTLResourceStorageModeShared]; res_add(out);
        mtl_sub_begin(); enc_b_copy_texture_buffer(blit(), tex_mtl(&t), 0, 0, MTLOriginMake(0,0,0), MTLSizeMake(64,64,1), out, 0, 256, 0); finish();
        CHECK(!memcmp(out.contents, alt, n), "BC3 misaligned copy_b2t observes earlier GPU write in same submission");
        mtl_tex_release(&t); res_remove(out);
    }

    // 3. Misaligned row stride on BC1 (row=132, +4 mod 8) and misaligned image stride on 2-layer BC1 array (img=514, +2 mod 8).
    {
        tex_t t = {.magic = MAGIC('T','E','X',0), .pool = &pool, .mem = mem + (320 << 10), .off = 320 << 10, .serial = 99111};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = 0x42, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&t.d, &t.L); mtl_tex_init(&t);
        copy_rec_st rec = {0};
        rec.cp = (p_copy_b2t){.src = (uint64_t)(buf + 2), .tex = &t, .r = {.width = 64, .height = 64, .depth = 1}};
        rec.st = (p_copy_strides){.row = 132, .image = 0};
        mtl_sub_begin(); copy_b2t(&rec.cp, (uint32_t)(8 + sizeof rec)); finish();
        id<MTLBuffer> out = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared]; res_add(out);
        mtl_sub_begin(); enc_b_copy_texture_buffer(blit(), tex_mtl(&t), 0, 0, MTLOriginMake(0,0,0), MTLSizeMake(64,64,1), out, 0, 128, 0); finish();
        int ok = 1;
        for (size_t y = 0; y < 16; y++) if (memcmp((uint8_t*)out.contents + y * 128, buf + 2 + y * 132, 128)) { ok = 0; break; }
        CHECK(ok, "BC1 misaligned offset + misaligned row stride copy_b2t exact");
        mtl_tex_release(&t); res_remove(out);

        tex_t arr = {.magic = MAGIC('T','E','X',0), .pool = &pool, .mem = mem + (384 << 10), .off = 384 << 10, .serial = 99112};
        arr.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = 0x42, .width = 32, .height = 32, .depth = 2, .levels = 1, .samples = 1};
        nvn_tex_layout(&arr.d, &arr.L); mtl_tex_init(&arr);
        copy_rec_st arec = {0};
        arec.cp = (p_copy_b2t){.src = (uint64_t)(buf + 64), .tex = &arr, .r = {.width = 32, .height = 32, .depth = 2}};
        arec.st = (p_copy_strides){.row = 64, .image = 514};
        mtl_sub_begin(); copy_b2t(&arec.cp, (uint32_t)(8 + sizeof arec)); finish();
        id<MTLBuffer> aout = [g_dev newBufferWithLength:1024 options:MTLResourceStorageModeShared]; res_add(aout);
        mtl_sub_begin();
        enc_b_copy_texture_buffer(blit(), tex_mtl(&arr), 0, 0, MTLOriginMake(0,0,0), MTLSizeMake(32,32,1), aout, 0, 64, 0);
        enc_b_copy_texture_buffer(blit(), tex_mtl(&arr), 1, 0, MTLOriginMake(0,0,0), MTLSizeMake(32,32,1), aout, 512, 64, 0);
        finish();
        CHECK(!memcmp(aout.contents, buf + 64, 512) && !memcmp((uint8_t*)aout.contents + 512, buf + 64 + 514, 512), "BC1 array misaligned image stride copy_b2t exact");
        mtl_tex_release(&arr); res_remove(aout);
    }

    // 4. Uncompressed RGBA8 (+2 mod 4) B2T and strided T2B (preserving row-padding sentinels), plus RGB565 (+1 mod 2, rb_swap_gpu).
    {
        tex_t t = {.magic = MAGIC('T','E','X',0), .pool = &pool, .mem = mem + (448 << 10), .off = 448 << 10, .serial = 99113};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = 0x25, .width = 32, .height = 32, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&t.d, &t.L); mtl_tex_init(&t);
        p_copy_b2t cp = {.src = (uint64_t)(buf + 2), .tex = &t, .r = {.width = 32, .height = 32, .depth = 1}};
        mtl_sub_begin(); copy_b2t(&cp, COPY_STRIDES_OFF); finish();
        memset(dst, 0x5A, blen);
        copy_rec_st rd = {0};
        rd.cp = (p_copy_b2t){.src = (uint64_t)(dst + 2), .tex = &t, .r = {.width = 32, .height = 32, .depth = 1}};
        rd.st = (p_copy_strides){.row = 134, .image = 0};
        mtl_sub_begin(); copy_t2b(&rd.cp, (uint32_t)(8 + sizeof rd)); finish();
        int ok = 1, pad_ok = 1;
        for (size_t y = 0; y < 32; y++) {
            if (memcmp(dst + 2 + y * 134, buf + 2 + y * 128, 128)) ok = 0;
            for (size_t x = 128; x < 134; x++) if (dst[2 + y * 134 + x] != 0x5A) pad_ok = 0;
        }
        CHECK(ok && pad_ok, "RGBA8 misaligned B2T and padded misaligned T2B exact with padding preserved");
        mtl_tex_release(&t);

        tex_t r5 = {.magic = MAGIC('T','E','X',0), .pool = &pool, .mem = mem + (512 << 10), .off = 512 << 10, .serial = 99114};
        r5.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = 0x3C, .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&r5.d, &r5.L); mtl_tex_init(&r5);
        p_copy_b2t r5_up = {.src = (uint64_t)(buf + 1), .tex = &r5, .r = {.width = 16, .height = 16, .depth = 1}};
        memset(dst, 0x77, blen);
        p_copy_b2t r5_dn = {.src = (uint64_t)(dst + 3), .tex = &r5, .r = {.width = 16, .height = 16, .depth = 1}};
        mtl_sub_begin(); copy_b2t(&r5_up, COPY_STRIDES_OFF); copy_t2b(&r5_dn, COPY_STRIDES_OFF); finish();
        CHECK(!memcmp(dst + 3, buf + 1, 16 * 16 * 2) && dst[2] == 0x77 && dst[3 + 512] == 0x77, "RGB565 odd-offset B2T + T2B round-trip exact");
        mtl_tex_release(&r5);
    }

    mtl_pool_del(dst); mtl_pool_del(buf);
    h_nvnMemoryPoolFinalize((NVNmemoryPool*)&pool); mtl_drain();
    munmap(dst, blen); munmap(buf, blen); munmap(mem, plen);
}

static void rgb3_cases(void) {
    size_t plen = 4u << 20, blen = 256u << 10;
    uint8_t *mem = mmap(NULL, plen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    uint8_t *buf = mmap(NULL, blen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    uint8_t *dst = mmap(NULL, blen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED && buf != MAP_FAILED && dst != MAP_FAILED, "rgb3 fixture allocation");
    pool_t pool; pool_builder_t pb = {.mem = mem, .size = plen, .flags = 0x22};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (NVNmemoryPoolBuilder *)&pb), "rgb3 pool initialized");
    mtl_pool_add(buf, blen); mtl_pool_add(dst, blen);

    // 1. RGB32F 256x1 uploaded in four 64x1 B2T chunks (Unrailed 2 CurveXYZTexture pattern): exact RGB + alpha 1.0f, T2B + ReadTexels + swizzle + gsb_store_buf.
    {
        float *srcf = (float *)(buf + 16);
        for (int i = 0; i < 256 * 3; i++) srcf[i] = (float)(i + 1) * 0.25f;
        tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .pool = &pool, .mem = mem + (64 << 10), .off = 64 << 10, .serial = 99200};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGB32F, .width = 256, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&t.d, &t.L); mtl_tex_init(&t);
        mtl_sub_begin();
        for (int c = 0; c < 4; c++) {
            p_copy_b2t cp = {.src = (uint64_t)(buf + 16 + c * 64 * 12), .tex = &t, .r = {.xoffset = c * 64, .width = 64, .height = 1, .depth = 1}};
            copy_b2t(&cp, COPY_STRIDES_OFF);
        }
        finish();
        id<MTLTexture> mt = tex_mtl(&t);
        CHECK(mt && mt.pixelFormat == MTLPixelFormatRGBA32Float, "RGB32F backed by RGBA32Float");
        id<MTLBuffer> raw = [g_dev newBufferWithLength:256 * 16 options:MTLResourceStorageModeShared]; res_add(raw);
        mtl_sub_begin();
        enc_b_copy_texture_buffer(blit(), mt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(256, 1, 1), raw, 0, 256 * 16, 0);
        finish();
        const float *got = (const float *)raw.contents;
        int alpha_ok = 1;
        for (int x = 0; x < 256; x++) {
            if (got[4 * x] != srcf[3 * x] || got[4 * x + 1] != srcf[3 * x + 1] || got[4 * x + 2] != srcf[3 * x + 2] || got[4 * x + 3] != 1.0f) alpha_ok = 0;
        }
        CHECK(alpha_ok, "RGB32F 4x64x1 B2T expanded RGB and alpha=1.0f exact");
        res_remove(raw);

        memset(dst, 0x5A, blen);
        p_copy_b2t rd = {.src = (uint64_t)(dst + 3), .tex = &t, .r = {.width = 256, .height = 1, .depth = 1}};
        mtl_sub_begin(); copy_t2b(&rd, COPY_STRIDES_OFF); finish();
        CHECK(!memcmp(dst + 3, buf + 16, 256 * 12) && dst[2] == 0x5A && dst[3 + 256 * 12] == 0x5A, "RGB32F odd-offset T2B exact with sentinels preserved");

        memset(dst, 0xA5, blen);
        NVNcopyRegion full = {.width = 256, .height = 1, .depth = 1};
        mtl_read_texels(&t, 0, 0, &full, dst, 256 * 12, 256 * 12);
        CHECK(!memcmp(dst, buf + 16, 256 * 12), "RGB32F ReadTexels from GPU texture exact");

        // Texture pool swizzle must force alpha to ONE.
        mtl_reg_tex(401, &t, NULL);
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> sv = tex_by_id(401);
        MTLTextureSwizzleChannels sc = sv ? sv.swizzle : MTLTextureSwizzleChannelsDefault;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(sv && sc.red == MTLTextureSwizzleRed && sc.green == MTLTextureSwizzleGreen && sc.blue == MTLTextureSwizzleBlue && sc.alpha == MTLTextureSwizzleOne, "RGB32F sampled view forces alpha=1");

        // gsb_store_buf mirrors 3-component bytes into CPU-readable storage.
        tex_t tm = {.magic = MAGIC('T', 'E', 'X', 0), .pool = &pool, .mem = mem + (128 << 10), .off = 128 << 10, .serial = 99201, .has_layout = 1};
        tm.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGB32F, .width = 256, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&tm.d, &tm.L); memset(tm.mem, 0, tm.L.size); mtl_tex_init(&tm);
        p_copy_b2t cpm = {.src = (uint64_t)srcf, .tex = &tm, .r = {.width = 256, .height = 1, .depth = 1}};
        mtl_sub_begin(); copy_b2t(&cpm, COPY_STRIDES_OFF); finish();
        uint8_t *lin = malloc(256 * 12);
        CHECK(!nvn_deswizzle(&tm.d, 0, 0, tm.mem, lin, 256 * 12) && !memcmp(lin, buf + 16, 256 * 12), "RGB32F B2T mirrored exact 3-component bytes into guest storage");
        free(lin);
        mtl_tex_release(&tm);
        mtl_tex_release(&t);
    }

    // 2. RGB8, RGB16F, RGB32UI 2D strided B2T + T2B from odd offsets, verifying alpha=1 bits and row-padding sentinels.
    {
        typedef struct { int fmt; int comp; uint32_t one; MTLPixelFormat pf; const char *name; } rgb3_case;
        static const rgb3_case cases[] = {
            {NVN_FORMAT_RGB8, 1, 0xFFu, MTLPixelFormatRGBA8Unorm, "RGB8"},
            {NVN_FORMAT_RGB16F, 2, 0x3C00u, MTLPixelFormatRGBA16Float, "RGB16F"},
            {NVN_FORMAT_RGB32UI, 4, 1u, MTLPixelFormatRGBA32Uint, "RGB32UI"},
        };
        for (size_t ci = 0; ci < sizeof cases / sizeof *cases; ci++) {
            int comp = cases[ci].comp, bpb = comp * 3, mbpb = comp * 4;
            size_t w = 13, h = 7, srow = w * (size_t)bpb + 5, drow = w * (size_t)bpb + 7;
            for (size_t i = 0; i < srow * h + 16; i++) buf[i] = (uint8_t)((i * 37 + ci * 19 + 3) & 0xFF);
            tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .pool = &pool, .mem = mem + ((256 + ci * 64) << 10), .off = (256 + ci * 64) << 10, .serial = 99210 + ci};
            t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = cases[ci].fmt, .width = (uint32_t)w, .height = (uint32_t)h, .depth = 1, .levels = 1, .samples = 1};
            nvn_tex_layout(&t.d, &t.L); mtl_tex_init(&t);
            copy_rec_st up = {0};
            up.cp = (p_copy_b2t){.src = (uint64_t)(buf + 1), .tex = &t, .r = {.width = (int)w, .height = (int)h, .depth = 1}};
            up.st = (p_copy_strides){.row = (int64_t)srow, .image = 0};
            mtl_sub_begin(); copy_b2t(&up.cp, (uint32_t)(8 + sizeof up)); finish();
            id<MTLTexture> mt = tex_mtl(&t);
            CHECK(mt && mt.pixelFormat == cases[ci].pf, "rgb3 format backed by matching 4-component Metal format");
            id<MTLBuffer> raw = [g_dev newBufferWithLength:w * h * (size_t)mbpb options:MTLResourceStorageModeShared]; res_add(raw);
            mtl_sub_begin();
            enc_b_copy_texture_buffer(blit(), mt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, 1), raw, 0, w * (size_t)mbpb, 0);
            finish();
            int alpha_ok = 1;
            const uint8_t *rp = (const uint8_t *)raw.contents;
            for (size_t y = 0; y < h; y++) for (size_t x = 0; x < w; x++) {
                const uint8_t *sp = buf + 1 + y * srow + x * (size_t)bpb;
                const uint8_t *mp = rp + (y * w + x) * (size_t)mbpb;
                if (memcmp(mp, sp, (size_t)bpb)) alpha_ok = 0;
                uint32_t got_a = 0; memcpy(&got_a, mp + bpb, (size_t)comp);
                if (got_a != cases[ci].one) alpha_ok = 0;
            }
            CHECK(alpha_ok, "rgb3 odd-offset strided B2T expanded RGB and alpha=1 exact");
            res_remove(raw);

            memset(dst, 0x6C, blen);
            copy_rec_st dn = {0};
            dn.cp = (p_copy_b2t){.src = (uint64_t)(dst + 3), .tex = &t, .r = {.width = (int)w, .height = (int)h, .depth = 1}};
            dn.st = (p_copy_strides){.row = (int64_t)drow, .image = 0};
            mtl_sub_begin(); copy_t2b(&dn.cp, (uint32_t)(8 + sizeof dn)); finish();
            int rt_ok = 1, pad_ok = (dst[2] == 0x6C);
            for (size_t y = 0; y < h; y++) {
                if (memcmp(dst + 3 + y * drow, buf + 1 + y * srow, w * (size_t)bpb)) rt_ok = 0;
                for (size_t k = w * (size_t)bpb; k < drow; k++) if (dst[3 + y * drow + k] != 0x6C) pad_ok = 0;
            }
            CHECK(rt_ok && pad_ok, "rgb3 odd-offset strided T2B round-trip exact with padding preserved");
            mtl_tex_release(&t);
        }
    }

    // 3. Packaged block-linear CPU upload and LINEAR CPU upload of RGB32F, plus TARGET_BUFFER rejection.
    {
        float lin_src[8 * 4 * 3];
        for (int i = 0; i < 8 * 4 * 3; i++) lin_src[i] = (float)(i - 10) * 0.5f;
        tex_t pk = {.magic = MAGIC('T', 'E', 'X', 0), .pool = &pool, .mem = mem + (512 << 10), .off = 512 << 10, .serial = 99220, .has_layout = 1};
        pk.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGB32F, .width = 8, .height = 4, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&pk.d, &pk.L);
        CHECK(!nvn_swizzle(&pk.d, 0, 0, lin_src, 8 * 12, pk.mem), "RGB32F packaged swizzle succeeded");
        mtl_tex_init(&pk);
        mtl_sub_begin(); id<MTLTexture> mt = tex_mtl(&pk); finish();
        CHECK(mt && mt.pixelFormat == MTLPixelFormatRGBA32Float, "RGB32F packaged upload created RGBA32Float");
        id<MTLBuffer> raw = [g_dev newBufferWithLength:8 * 4 * 16 options:MTLResourceStorageModeShared]; res_add(raw);
        mtl_sub_begin();
        enc_b_copy_texture_buffer(blit(), mt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 4, 1), raw, 0, 8 * 16, 0);
        finish();
        const float *got = (const float *)raw.contents;
        int ok = 1;
        for (int i = 0; i < 32; i++) if (got[4 * i] != lin_src[3 * i] || got[4 * i + 1] != lin_src[3 * i + 1] || got[4 * i + 2] != lin_src[3 * i + 2] || got[4 * i + 3] != 1.0f) ok = 0;
        CHECK(ok, "RGB32F packaged CPU upload expanded RGB and alpha=1.0f exact");
        res_remove(raw);
        mtl_tex_release(&pk);

        tex_t lt = {.magic = MAGIC('T', 'E', 'X', 0), .pool = &pool, .mem = mem + (640 << 10), .off = 640 << 10, .serial = 99221};
        lt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGB32F, .width = 8, .height = 4, .depth = 1, .levels = 1, .samples = 1, .flags = NVN_TEXTURE_FLAGS_LINEAR, .stride = 128};
        nvn_tex_layout(&lt.d, &lt.L);
        for (int y = 0; y < 4; y++) memcpy((uint8_t *)lt.mem + y * 128, lin_src + y * 8 * 3, 8 * 12);
        mtl_tex_init(&lt);
        mtl_sub_begin(); id<MTLTexture> lmt = tex_mtl(&lt); finish();
        CHECK(lmt && !lmt.buffer && lmt.pixelFormat == MTLPixelFormatRGBA32Float, "RGB32F LINEAR uploaded as widened private texture");
        id<MTLBuffer> lraw = [g_dev newBufferWithLength:8 * 4 * 16 options:MTLResourceStorageModeShared]; res_add(lraw);
        mtl_sub_begin();
        enc_b_copy_texture_buffer(blit(), lmt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 4, 1), lraw, 0, 8 * 16, 0);
        finish();
        const float *lgot = (const float *)lraw.contents;
        int lok = 1;
        for (int i = 0; i < 32; i++) if (lgot[4 * i] != lin_src[3 * i] || lgot[4 * i + 1] != lin_src[3 * i + 1] || lgot[4 * i + 2] != lin_src[3 * i + 2] || lgot[4 * i + 3] != 1.0f) lok = 0;
        CHECK(lok, "RGB32F LINEAR CPU upload expanded RGB and alpha=1.0f exact");
        res_remove(lraw);
        mtl_tex_release(&lt);

        tex_t bt = {.magic = MAGIC('T', 'E', 'X', 0), .pool = &pool, .mem = mem + (768 << 10), .off = 768 << 10, .serial = 99222};
        bt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_BUFFER, .format = NVN_FORMAT_RGB32F, .width = 16, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&bt.d, &bt.L); mtl_tex_init(&bt);
        CHECK(tex_buffer(&bt) == nil, "RGB32F TARGET_BUFFER remains rejected (no 12-byte Metal texture buffer)");
        mtl_tex_release(&bt);
    }

    mtl_pool_del(dst); mtl_pool_del(buf);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain();
    munmap(dst, blen); munmap(buf, blen); munmap(mem, plen);
}

int main(void) { @autoreleasepool {
    mtl_init(); compressed_copy_chunk_case(0); compressed_copy_chunk_case(1); unaligned_copy_cases(); rgb3_cases();
    printf("t_compressed_copy: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
