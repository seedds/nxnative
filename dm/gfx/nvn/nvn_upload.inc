// Texture families, resolution/upgrade, upload batching, and memory stats (included by nvn_mtl.m).
// The serial tables' change generation (g_ser_gen) and its notes are nvn_owner.m's: own_note, own_epoch, own_note_at
// The sharing table (textures shared by storage: pool + offset + description) is nvn_owner.m's: own_alias_take, own_alias_publish, own_view_put, own_upgrade,
// own_alias_drop_pool_locked (nvn_owner.h), and so are retirement's waiting objects (own_retire_locked). What stays here under g_smu: the shared packaged textures
// (g_pkg_share, weak, partitioned by pool) and the image descriptions (g_image_desc)
// Live image descriptions eligible for resolution families, including those not used yet. A dynamic-resolution family declares its largest image before any particular
// resolution is used. Keeping only descriptions here lets its first allocation cover that family exactly, without allocating every resolution or rounding to a power of two.
// Indexed by serial (O(1) delete on Finalize), pool (O(k) pool finalize), and {pool, off} (O(siblings) family lookup) under g_smu.
typedef struct { uint64_t pool; int64_t off; } image_desc_loc;
typedef struct image_desc_ent { tex_t t; struct image_desc_ent *pool_prev, *pool_next, *loc_prev, *loc_next; } image_desc_ent;
static nvn_hmap g_image_desc = {.klen = 8};                         // serial → malloc'ed image_desc_ent, under g_smu
static nvn_hmap g_image_desc_pool = {.klen = 8};                    // pool → head of pool_next list, under g_smu
static nvn_hmap g_image_desc_loc = {.klen = sizeof(image_desc_loc)}; // {pool, off} → head of loc_next list, under g_smu
// GPU-written compressible images and render targets, with or without the image flag: Ocarina of Time's dynamic-resolution depth buffer (COMPRESSIBLE alone, a VIRTUAL pool) made
// 15 live Depth32Float descriptions of 1,882-1,920 pixels at one offset, 14.5 MB each, until they shared a heap. Display, video, linear and sparse images keep their own path
static void image_desc_unlink_locked(image_desc_ent *e) {
    uint64_t pk = (uint64_t)(uintptr_t)e->t.pool;
    if (e->pool_prev) e->pool_prev->pool_next = e->pool_next;
    else if (e->pool_next) nvn_hm_put(&g_image_desc_pool, &pk, e->pool_next);
    else nvn_hm_del(&g_image_desc_pool, &pk);
    if (e->pool_next) e->pool_next->pool_prev = e->pool_prev;
    e->pool_prev = e->pool_next = NULL;
    image_desc_loc lk = {pk, e->t.off};
    if (e->loc_prev) e->loc_prev->loc_next = e->loc_next;
    else if (e->loc_next) nvn_hm_put(&g_image_desc_loc, &lk, e->loc_next);
    else nvn_hm_del(&g_image_desc_loc, &lk);
    if (e->loc_next) e->loc_next->loc_prev = e->loc_prev;
    e->loc_prev = e->loc_next = NULL;
}
static void image_desc_put_locked(image_desc_ent *e) {
    image_desc_ent *old = nvn_hm_put(&g_image_desc, &e->t.serial, e);
    if (old) { image_desc_unlink_locked(old); free(old); }
    uint64_t pk = (uint64_t)(uintptr_t)e->t.pool;
    image_desc_ent *phead = nvn_hm_get(&g_image_desc_pool, &pk);
    e->pool_prev = NULL; e->pool_next = phead;
    if (phead) phead->pool_prev = e;
    nvn_hm_put(&g_image_desc_pool, &pk, e);
    image_desc_loc lk = {pk, e->t.off};
    image_desc_ent *lhead = nvn_hm_get(&g_image_desc_loc, &lk);
    e->loc_prev = NULL; e->loc_next = lhead;
    if (lhead) lhead->loc_prev = e;
    nvn_hm_put(&g_image_desc_loc, &lk, e);
}
static void image_desc_del_locked(uint64_t serial) {
    image_desc_ent *e = nvn_hm_del(&g_image_desc, &serial);
    if (!e) return;
    image_desc_unlink_locked(e);
    free(e);
}
static void image_desc_drop_pool(const void *pool) {   // caller holds g_smu
    uint64_t pk = (uint64_t)(uintptr_t)pool;
    for (image_desc_ent *e = nvn_hm_del(&g_image_desc_pool, &pk); e;) {
        image_desc_ent *nx = e->pool_next;
        image_desc_loc lk = {pk, e->t.off};
        nvn_hm_del(&g_image_desc_loc, &lk);
        nvn_hm_del(&g_image_desc, &e->t.serial);
        free(e);
        e = nx;
    }
}
// On memory pool Finalize, the pool's textures and the serial entries that name them go (own_pool_finalize_locked says why), its image descriptions go, then its texture IDs
static void treg_finalize_pool(const void *pool, void (^drop_owner)(const uint64_t *gone_sers, size_t ngone));
static void treg_drop_unmap_range(const void *pool, int64_t lo, int64_t hi);
static void ua_drop_pool(const void *pool);
static void ua_upgrade(id<MTLTexture> old_base, id<MTLTexture> new_base);
static void ua_note_write(const tex_t *t, id<MTLTexture> mt, int is_clear, int zero_clear);
static void ua_note_cpu_write(const tex_t *t, id<MTLTexture> mt);
void mtl_tex_init(const tex_t *t) {
    if (!t->serial) return;
    movie_tex_reinit(t);
    image_desc_ent *desc = family_shape(t) ? calloc(1, sizeof *desc) : NULL; if (desc) desc->t = *t;
    os_unfair_lock_lock(&g_smu);
    own_tex_live_put_locked(t);
    if (desc) image_desc_put_locked(desc);
    os_unfair_lock_unlock(&g_smu);
    if (t->pool && !(t->pool->flags & NVN_MEMORY_POOL_FLAGS_PHYSICAL) && t->mem && t->L.size) {
        int block_linear = t->d.target != NVN_TEXTURE_TARGET_BUFFER &&
                           !(t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET));
        if (block_linear) vtex_add(t->serial, t->pool, (uintptr_t)t->mem, (uintptr_t)t->mem + t->L.size, (t->d.flags & NVN_TEXTURE_FLAGS_SPARSE) != 0);
        else mtl_vtouch_add(t->mem, t->L.size);
    }
}
__attribute__((weak)) void *dm_gl_retain_texture_2d(uint32_t name) { (void)name; return NULL; }
int mtl_tex_init_gl(tex_t *t, uint32_t name) {
    @autoreleasepool {
        id<MTLTexture> tex = (__bridge_transfer id<MTLTexture>)dm_gl_retain_texture_2d(name);
        NVNformat format;
        switch (tex.pixelFormat) {
            case MTLPixelFormatRGBA8Unorm: format = NVN_FORMAT_RGBA8; break;
            case MTLPixelFormatRGBA8Unorm_sRGB: format = NVN_FORMAT_RGBA8_SRGB; break;
            case MTLPixelFormatR8Unorm: format = NVN_FORMAT_R8; break;
            case MTLPixelFormatRG8Unorm: format = NVN_FORMAT_RG8; break;
            default: MLOG("[RED] NVN texture import: unsupported GL texture %u (Metal format %lu)", name, (unsigned long)tex.pixelFormat); return 0;
        }
        t->d = (nvn_texdesc){
            .target = NVN_TEXTURE_TARGET_2D, .format = format,
            .width = (uint32_t)tex.width, .height = (uint32_t)tex.height,
            .depth = 1, .levels = (uint32_t)tex.mipmapLevelCount,
        };
        mtl_tex_init(t);
        res_add(tex);
        tex_put(t->serial, tex);
        return 1;
    }
}
void mtl_alias_drop_pool(const void *pool) {
    if (!pool) return;
    // Mark descriptors gone under g_rmu before tearing down owner state under g_smu, holding both across the handoff (lock order g_rmu → g_smu):
    // a concurrent replay lookup cannot re-create and re-publish a host texture on the finalizing pool between own_pool_finalize_locked and treg_gone,
    // nor see CPU-written classification dropped before the ID is marked gone ("-[NvPkg buffer]: unrecognized selector", reference/nvn-objects.md).
    treg_finalize_pool(pool, ^(const uint64_t *gone_sers, size_t ngone) { @autoreleasepool {
        os_unfair_lock_lock(&g_smu);
        image_desc_drop_pool(pool);
        NSMutableSet *pkgs = [NSMutableSet set];   // the pool's packaged textures and any finalized-serial ghost entries of this pool: they end with the pool as its live textures do
        { uint64_t pkey = (uint64_t)(uintptr_t)pool;   // a later pool at this address holds other bytes (g_pkg_share)
          nvn_hmap *pm = nvn_hm_del(&g_pkg_share, &pkey);
          if (pm) {
              for (uint32_t i = 0; i < pm->cap; i++) {
                  if (!pm->vals[i]) continue;
                  NvPkg *pk = ((NvPkgRef *)(__bridge id)pm->vals[i])->pkg;
                  if (pk) [pkgs addObject:pk];
                  CFRelease(pm->vals[i]);
              }
              free(pm->keys); free(pm->vals); free(pm);
          } }
        for (size_t i = 0; i < ngone; i++) {
            id go = (__bridge id)own_ghost_ref_locked(gone_sers[i]);
            if (go) [pkgs addObject:go];
        }
        Class pkg_cls = [NvPkg class];
        own_ghost_each_locked(^(uint64_t serial, id o) {
            (void)serial;
            if (object_getClass(o) == pkg_cls && ((NvPkg *)o)->pool == pool) [pkgs addObject:o];
        });
        for (id o in pkgs) if (object_getClass(o) == pkg_cls) pkg_hot_retire((NvPkg *)o);
        own_pool_finalize_locked(pool, (__bridge CFSetRef)pkgs);   // the pool's textures and every serial entry that names one (nvn_owner.m; targeted notes, treg_finalize_pool marked the pool's IDs gone)
        os_unfair_lock_unlock(&g_smu);
    } });
    pkg_hot_drop_pool(pool);
    cpu_tex_drop_pool(pool);
    movie_tex_drop_pool(pool);
    wt_drop_pool(pool);
    gws_drop_pool(pool);
    ua_drop_pool(pool);
}
// Sparse virtual pool unmap/overwrite (nvnMemoryPoolMapVirtual): clear stale GPU-written storage marks and evict overlapping sharing-table textures (and their serial entries/views)
// so unmapped render-target heaps do not stay stranded in g_alias across persistent virtual pools (GitHub issue #4063). Caller must NOT hold g_vp_mu, g_rmu, or g_smu.
void mtl_alias_drop_range(const void *pool, const void *base, uint64_t off, uint64_t size) {
    if (!pool || !size || off > (uint64_t)INT64_MAX || size > (uint64_t)INT64_MAX - off) return;
    if (base) {
        uintptr_t lo = (uintptr_t)base + (uintptr_t)off, hi = lo + (uintptr_t)size;
        if (hi > lo) {
            gws_drop_range(lo, hi);
            mtl_vtex_drop_range((const void *)lo, hi - lo);
        }
    }
    treg_drop_unmap_range(pool, (int64_t)off, (int64_t)(off + size));
}
int dm_sdk_ounce(void);
static int img_pool_writable_format(MTLPixelFormat pf, int target);
// Lazy ShaderWrite for non-IMAGE NVN2 textures (DM_NVN_LAZY_SW=0|1, default 1): keep Apple Silicon hardware
// lossless compression until a writable bindless image pool (NVN_RB_IMGP) latches their (target, class, atom) class.
static int lazy_sw_on(void) {
    static int v = -1;
    if (v < 0) {
        const char *e = getenv("DM_NVN_LAZY_SW");
        v = e ? atoi(e) != 0 : 1;
        if (!v) MLOG("DM_NVN_LAZY_SW=0: non-IMAGE NVN2 textures receive MTLTextureUsageShaderWrite at creation");
    }
    return v;
}
static _Atomic uint64_t g_nvn2_sw_latched_mask;
static _Atomic int g_nvn2_sw_unlatched_made;
static inline int nvn2_sw_class_bit(int dtt, int dpf, int atom) {
    if (dtt < 0 || dtt >= 10 || dpf < 0 || dpf >= 3) return -1;
    return (dtt * 3 + dpf) * 2 + (atom ? 1 : 0);
}
static int pool_bridge_pair(int have, int want);
static MTLTextureType ttype(int target, int fallback);
static int mtl_pf_dpf(MTLPixelFormat pf);
static inline int nvn2_sw_tex_latched(const tex_t *t, MTLPixelFormat pf) {
    uint64_t m = atomic_load_explicit(&g_nvn2_sw_latched_mask, memory_order_acquire);
    if (!m) return 0;
    int dtt = t->d.target == NVN_TEXTURE_TARGET_BUFFER ? (int)MTLTextureTypeTextureBuffer : (int)ttype(t->d.target, MTLTextureType2D);
    int dpf = mtl_pf_dpf(pf);
    int pfv = pf == MTLPixelFormatRGB9E5Float;   // tex_desc always grants PixelFormatView to RGB9E5Float render targets
    int atom_ok = pf_atomic(pf);
    for (int wd = 0; wd < 10; wd++) {
        if (wd != dtt && !pool_bridge_pair(dtt, wd)) continue;
        if (pfv) {
            for (int k = 0; k < 3; k++) {
                int b0 = nvn2_sw_class_bit(wd, k, 0);
                if (b0 >= 0 && (m & (1ull << b0))) return 1;
            }
        } else {
            // Formatted bindless image stores (SUST.P) emit TextureFormat.Unknown -> NVN_DPF_FLOAT; img_needs_class_view_pf
            // returns 0 for NVN_DPF_FLOAT on all non-buffer formats, so a FLOAT latch covers FLOAT, UINT, and SINT alike.
            int bf = nvn2_sw_class_bit(wd, NVN_DPF_FLOAT, 0);
            if (bf >= 0 && (m & (1ull << bf))) return 1;
            int b0 = nvn2_sw_class_bit(wd, dpf, 0);
            if (b0 >= 0 && (m & (1ull << b0))) return 1;
        }
        if (atom_ok) {
            int b1 = nvn2_sw_class_bit(wd, dpf, 1);
            if (b1 >= 0 && (m & (1ull << b1))) return 1;
        }
    }
    return 0;
}
static MTLTextureUsage img_usage(const tex_t *t, MTLPixelFormat pf) {
    // NVN2 shaders can store through a texture descriptor with no IMAGE flag. Keep compatible non-IMAGE Metal textures
    // compressed until a writable bindless image pool (NVN_RB_IMGP) latches their class, without changing CPU-backed resolution.
    if (!(t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && (!dm_sdk_ounce() || t->d.samples > 1 || (t->d.flags & NVN_TEXTURE_FLAGS_VIDEO_DECODE) ||
        fmt_compressed(t->d.format) || fmt_depth(t->d.format) || !img_pool_writable_format(pf, t->d.target))) return 0;
    if (!(t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && lazy_sw_on() &&
        t->d.target != NVN_TEXTURE_TARGET_BUFFER && !(t->d.flags & NVN_TEXTURE_FLAGS_SPARSE) && !nvn2_sw_tex_latched(t, pf)) {
        if (!atomic_load_explicit(&g_nvn2_sw_unlatched_made, memory_order_relaxed))
            atomic_store_explicit(&g_nvn2_sw_unlatched_made, 1, memory_order_release);
        return 0;
    }
    return MTLTextureUsageShaderWrite | (pf_atomic(pf) ? MTLTextureUsageShaderAtomic : 0);
}
// Metal leaves MTLTextureUsageShaderAtomic out of a texture's usage property (0x3 for a texture made with 0x23), so it cannot be read back: every shader-writable R32Uint / R32Sint
// texture the host makes has it (img_usage, tex_upgrade, dummy_img_atomic), and that is what this tests
static int tex_atomic_capable(id<MTLTexture> base) { return pf_atomic(base.pixelFormat) && (base.usage & MTLTextureUsageShaderWrite); }   // RG32Uint too on Apple GPU family 9 (pf_atomic)
// Metal runs texture atomics only on R32Uint / R32Sint storage, while NVN takes them on any 32-bit format through an R32 image: Ocarina of Time's NDSR upscaler ORs into an RGBA8 target (d17eefaff4f0bc23).
// Such a texture moves to R32 storage, the same bytes, with its own format as a view for rendering and sampling (tex_upgrade). Not packaged textures: those are the guest's bytes, uploaded
static int tex_atomic_alias(id<MTLTexture> base) {
    MTLPixelFormat pf = base.pixelFormat;
    int bytes32 = pf == MTLPixelFormatRGBA8Unorm || pf == MTLPixelFormatRGBA8Unorm_sRGB || pf == MTLPixelFormatBGRA8Unorm || pf == MTLPixelFormatBGRA8Unorm_sRGB || pf == MTLPixelFormatRGBA8Snorm
        || pf == MTLPixelFormatRGBA8Uint || pf == MTLPixelFormatRGBA8Sint || pf == MTLPixelFormatRGB10A2Unorm || pf == MTLPixelFormatRGB10A2Uint || pf == MTLPixelFormatRG11B10Float || pf == MTLPixelFormatRGB9E5Float
        || pf == MTLPixelFormatRG16Unorm || pf == MTLPixelFormatRG16Snorm || pf == MTLPixelFormatRG16Uint || pf == MTLPixelFormatRG16Sint || pf == MTLPixelFormatRG16Float || pf == MTLPixelFormatR32Float;
    return bytes32 && (base.textureType == MTLTextureType2D || base.textureType == MTLTextureType2DArray || base.textureType == MTLTextureType3D) && base.sampleCount == 1 && base.storageMode == MTLStorageModePrivate && !base.buffer && !base.isSparse;
}
static MTLTextureDescriptor *tex_desc(const tex_t *t, int packaged) {
    uint32_t pf = 0; uint8_t swz[4];
    if (!nvn_fmt_to_mtl(t->d.format, &pf, swz) || !pf) { RED_ONCE(0, "texture format %#x has no Metal equivalent (first case)", t->d.format); return nil; }
    // Catch dimensions that would cause Metal's descriptor validation to abort.
    if (tex_2d_size_exceeds_limit(t) || t->d.depth > 2048) { RED_ONCE(71, "texture size exceeds Metal limits: %u×%u×%u levels %u format %#x target %d (first case ser=%llu)", t->d.width, t->d.height, t->d.depth, t->d.levels, t->d.format, t->d.target, (unsigned long long)t->serial); return nil; }
    MTLTextureDescriptor *d = [MTLTextureDescriptor new];
    d.pixelFormat = (MTLPixelFormat)pf;
    d.width = t->d.width ? t->d.width : 1; d.height = t->d.height ? t->d.height : 1; d.depth = 1; d.arrayLength = 1;
    d.mipmapLevelCount = t->d.levels ? t->d.levels : 1;
    switch (t->d.target) {
        // 1D / 1D array are created as one-row 2D / 2D array textures: translated shaders never declare texture1d (0 in all five games' libraries) and always sample them as 2D; a Metal 1D texture bound to a texture2d argument is a type mismatch with undefined reads.
        // Super Mario 3D World + Bowser's Fury's material shaders sample 64x1 R32F 1D lookup tables heavily every frame (on Maxwell a 2D sample of a 1D texture reads that one row)
        case 0: d.textureType = MTLTextureType2D; d.height = 1; break;
        case 2: d.textureType = MTLTextureType3D; d.depth = t->d.depth; break;
        case 3: d.textureType = MTLTextureType2DArray; d.arrayLength = t->d.height; d.height = 1; break;
        case 4: d.textureType = MTLTextureType2DArray; d.arrayLength = t->d.depth; break;
        case 5: d.textureType = MTLTextureType2DMultisample; d.sampleCount = t->d.samples; d.mipmapLevelCount = 1; break;
        case 6: d.textureType = MTLTextureType2DMultisampleArray; d.sampleCount = t->d.samples; d.arrayLength = t->d.depth; d.mipmapLevelCount = 1; break;
        // Cube textures are created as 6-layer 2D arrays and sampled through cube / cube array views made by tex_fit: Metal only allows cube array views of a 2D array base texture (not of a cube base).
        // The Legend of Zelda: Breath of the Wild has 1512 shaders that sample the environment light probes as a cube array while a single cube texture is bound (texture ID 1064 onwards): with mismatched types the reads are undefined, and every lit surface came out black
        case 8: d.textureType = MTLTextureType2DArray; d.arrayLength = 6; break;
        // Cube arrays likewise, as a 2D array of all their faces: NVN gives a cube array's depth in layer-faces (a multiple of 6), where a Metal cube array's arrayLength counts cubes.
        // Created as a cube array with arrayLength = depth, DRAGON QUEST XI S's 510-face one (85 cubes, made when its prologue movie ends) asked for 510 cubes, past Metal's 341, and Metal aborted the process
        case 9: d.textureType = MTLTextureType2DArray; d.arrayLength = t->d.depth; break;
        case 10: RED_ONCE(1, "buffer textures (TARGET_BUFFER) not implemented"); return nil;
        default: d.textureType = MTLTextureType2D; break;
    }
    // Fields NVN takes that Metal refuses: Metal aborts the process on them (-[MTLTextureDescriptorInternal validateWithDevice:]). An array or 3D texture of no layers gets one; one of
    // more than 2048 is not made. More levels than the size holds (on NVN the extra ones are 1x1; a mod's 1x1 texture declaring 9, MacNativeGames f864eb0): made with the levels the
    // size holds, and copies to the others are skipped (tex_level_ok). A multisample texture of a sample count the GPU lacks
    // (gpu_samples) is made with the most it has: not made, all that is drawn into it was lost (Bad North's islands, 8 samples, black on an M2 Max). A shader that reads a sample past the last gets 0,
    // as from a texture not made. One of one sample has no Metal form and is not made, as a texture past Metal's size limits
    if (d.depth < 1) d.depth = 1;
    if (d.arrayLength < 1) d.arrayLength = 1;
    if (d.arrayLength > 2048) { RED_ONCE(113, "texture of %lu layers exceeds Metal's 2048: not made (format %#x target %d, first case ser=%llu)", (unsigned long)d.arrayLength, t->d.format, t->d.target, (unsigned long long)t->serial); return nil; }
    NSUInteger big = MAX(d.width, d.height), fit = 1;
    if (d.textureType == MTLTextureType3D) big = MAX(big, d.depth);
    while (big >> fit) fit++;
    if (d.mipmapLevelCount > fit) {
        RED_ONCE(114, "texture %u×%u×%u declares %lu levels, its size holds %lu: made with %lu, the others are not kept (format %#x, first case ser=%llu)", t->d.width, t->d.height, t->d.depth,
                 (unsigned long)d.mipmapLevelCount, (unsigned long)fit, (unsigned long)fit, t->d.format, (unsigned long long)t->serial);
        d.mipmapLevelCount = fit;
    }
    if (d.textureType == MTLTextureType2DMultisample || d.textureType == MTLTextureType2DMultisampleArray) {
        uint32_t have = gpu_samples((uint32_t)d.sampleCount);
        if (have >= 2 && have != d.sampleCount) {
            static _Atomic int once;
            if (!atomic_exchange(&once, 1)) MLOG("multisample texture of %lu samples: made with %u, the most this GPU has (format %#x, first case ser=%llu)", (unsigned long)d.sampleCount, have, t->d.format, (unsigned long long)t->serial);
            d.sampleCount = have;
        }
        if (d.sampleCount < 2 || ![g_dev supportsTextureSampleCount:d.sampleCount]) {
            RED_ONCE(115, "multisample texture of %lu samples: this GPU has no such texture, not made (format %#x, first case ser=%llu)", (unsigned long)d.sampleCount, t->d.format, (unsigned long long)t->serial);
            return nil;
        }
    }
    d.storageMode = MTLStorageModePrivate;   // Render targets and assets both go in GPU private storage (lossless compression available)
    d.usage = MTLTextureUsageShaderRead | (fmt_compressed(t->d.format) || packaged ? 0 : MTLTextureUsageRenderTarget)
            | img_usage(t, d.pixelFormat);   // Image usage: shader-writable (compute kernels generating the 3D color lookup table, etc.
    // A depth-stencil texture has the format-view usage from the start: its stencil is read through an X32_Stencil8 view (stencil-mode views and textures, the depth-stencil copy), which Metal's
    // contract allows only with that usage. Apple GPUs read the view correctly without it, but the API validation layer aborts the process at the first such view (PR #106, found on Luigi's
    // Mansion 3), and upgrading later would recreate a depth buffer in use. Unlike colour formats it costs nothing measured: on an M4 Pro a 2560x1440 one has the same allocated size and the same
    // GPU time over eight load / store passes with and without it
    if (d.pixelFormat == MTLPixelFormatDepth32Float_Stencil8) d.usage |= MTLTextureUsagePixelFormatView;
    // An RGB9E5 texture the GPU writes has the format-view usage from the start too: NVIDIA's GPUs have no RGB9E5 colour target, so a game draws into one through an R32_UI view
    // of it (rt_view_upgrade), packing the bits in its shader. Nintendo Switch Sports Resort's NDSR upscaler input is one, made again at each new size of its dynamic resolution: without
    // this every one of them was upgraded (copied into a new texture) at its first pass, 27 in 80 s of its menus
    if (d.pixelFormat == MTLPixelFormatRGB9E5Float && (d.usage & MTLTextureUsageRenderTarget)) d.usage |= MTLTextureUsagePixelFormatView;
    // Once img_fit_upgrade() upgrades a (pixelFormat, textureType) pair for shader format-view reinterpretation (e.g. UE5 transient / DRS R32Uint / RG32Uint / RGBA32Uint textures
    // sampled through float slots via tex_float_fit), give new textures of that pair PixelFormatView from creation to avoid repeated reallocation, copy blits, and g_ser_gen cache flushes.
    if (!(d.usage & MTLTextureUsagePixelFormatView) && pfv_latched(d.pixelFormat, d.textureType)) d.usage |= MTLTextureUsagePixelFormatView;
    return d;
}
// A level's size as its Metal texture holds it (tex_desc): width, rows, and depth planes (z may be NULL). A 1D (target 0) or 1D array (3) texture is one row; a 1D array's NVN
// height is its layer count. Taken as rows, every layer of a 1D array went up as many rows tall as the array has layers: PRAGMATA's 512x64 R16F light-profile LUT went up as 64
// copies of 64 rows into one-row slices, which Metal's validation refuses and which without it wrote past each slice into the next layers
static void tex_zero_fill(id<MTLTexture> mt);
static void tex_zero_fill_rt(const tex_t *t, id<MTLTexture> mt);
static id<MTLTexture> zp_take(id<MTLTexture> a);
static id<MTLTexture> fam_decompress(const tex_t *t, id<MTLTexture> base0, MTLTextureUsage add_usage);
static uint64_t g_pfv_upgrades;
static id<MTLTexture> tex_upgrade(const tex_t *t, id<MTLTexture> asked, MTLTextureUsage add, MTLPixelFormat view_pf) {
    sub_haz_tex(t, SUB_HAZ_RTMD_TEX);
    id holder = t->serial ? tex_get(t->serial) : nil;
    // A serial may hold a storage-sharing view (or an NvPkg sRGB / linear twin view) of the asked texture, or the asked texture may be that view. Rebuild the view on the upgraded parent with its original mip range.
    id<MTLTexture> view = nil;
    if ([holder isKindOfClass:[NvPkg class]]) {
        NvPkg *pk = holder;
        if (pk->twin && (asked == pk->twin || asked.parentTexture == pk->twin)) view = pk->twin;
    } else if (obj_is_tex(holder) && ((id<MTLTexture>)holder).parentTexture
               && (holder == asked || ((id<MTLTexture>)holder).parentTexture == asked)) {
        view = holder;
    }
    id<MTLTexture> base = view ? view.parentTexture : asked;
    if (base.isSparse) { RED_ONCE(149, "a placement sparse texture needs usage %#lx it was not made with (ser=%llu format %#x): kept as it is, not remade whole", (unsigned long)add, (unsigned long long)t->serial, t->d.format); return base; }
    id<MTLBuffer> backing = base.buffer;
    int reinterpret = (add & MTLTextureUsageShaderAtomic) && !pf_atomic(base.pixelFormat);   // an RG32Uint texture takes 64-bit atomics as it is (pf_atomic)
    if (reinterpret && (!tex_atomic_alias(base) || !pf_r32i(view_pf) || [holder isKindOfClass:[NvPkg class]])) return asked;
    // A resolution-family texture (NvImageHeap) upgrades the whole family together in one uncompressed heap instead of breaking each sibling out into a standalone allocation
    // (Indiana Jones's 64-sibling R32Float 10-mip DRS family needing PixelFormatView broke out of one 11 MB heap into 64 standalone allocations totaling 414 MB).
    if (!reinterpret && !backing && ![holder isKindOfClass:[NvPkg class]] && fam_owner(base, NULL)) {
        id<MTLTexture> migrated = fam_decompress(t, base, add);
        if (migrated) {
            if (view) {
                id h2 = t->serial ? tex_get(t->serial) : nil;
                if (obj_is_tex(h2) && ((id<MTLTexture>)h2).parentTexture == migrated) return h2;
                NSUInteger ns = view.textureType == MTLTextureType3D ? 1 : view.arrayLength * (view.textureType == MTLTextureTypeCube || view.textureType == MTLTextureTypeCubeArray ? 6 : 1);
                id<MTLTexture> nv = [migrated newTextureViewWithPixelFormat:view.pixelFormat textureType:view.textureType levels:NSMakeRange(view.parentRelativeLevel, view.mipmapLevelCount) slices:NSMakeRange(view.parentRelativeSlice, ns) swizzle:view.swizzle];
                if (nv) return nv;
            }
            return migrated;
        }
    }
    MTLTextureDescriptor *d = [MTLTextureDescriptor new];
    d.textureType = base.textureType; d.pixelFormat = base.pixelFormat; d.width = base.width; d.height = base.height; d.depth = base.depth;   // Keep the original format, only add the format-view usage
    d.arrayLength = base.arrayLength; d.mipmapLevelCount = base.mipmapLevelCount; d.sampleCount = base.sampleCount;
    d.storageMode = base.storageMode; d.cpuCacheMode = base.cpuCacheMode; d.hazardTrackingMode = base.hazardTrackingMode;
    d.resourceOptions = base.resourceOptions; d.usage = base.usage | add | (tex_atomic_capable(base) ? MTLTextureUsageShaderAtomic : 0);   // the usage property leaves the atomic usage out
    // A linear texture aliases the guest pool. Adding usage must keep that backing: a new standalone texture copies the old pixels once, but later GPU writes never reach the CPU map.
    id<MTLTexture> upgraded;
    id base_meta = objc_getAssociatedObject(base, &g_tex_meta_key);
    if (reinterpret) {
        d.pixelFormat = view_pf; d.usage |= MTLTextureUsagePixelFormatView;
        id<MTLTexture> raw = [g_dev newTextureWithDescriptor:d];
        upgraded = raw ? [raw newTextureViewWithPixelFormat:base.pixelFormat] : nil;
        if (upgraded) { res_add(raw); if (base_meta) objc_setAssociatedObject(raw, &g_tex_meta_key, base_meta, OBJC_ASSOCIATION_RETAIN_NONATOMIC); NvAtomicRaw *own = [NvAtomicRaw new]; own->raw = raw; objc_setAssociatedObject(upgraded, &g_atomic_raw_key, own, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    } else upgraded = backing ? [backing newTextureWithDescriptor:d offset:base.bufferOffset bytesPerRow:base.bufferBytesPerRow] : [g_dev newTextureWithDescriptor:d];
    if (!upgraded) { RED_ONCE(45, "texture upgrade failed ser=%llu format %lu → %lu usage %#lx", t->serial, (unsigned long)base.pixelFormat, (unsigned long)view_pf, (unsigned long)d.usage); return base; }
    if (!reinterpret) { if (base_meta) objc_setAssociatedObject(upgraded, &g_tex_meta_key, base_meta, OBJC_ASSOCIATION_RETAIN_NONATOMIC); res_add(upgraded); }
    id<MTLTexture> upgraded_view = nil;
    int was_zp = !backing && zp_take(base) != nil;
    int copy_src = !backing && !was_zp && fam_is_valid(base);
    if (!backing && !copy_src) {
        if (was_zp) tex_zero_fill_rt(t, upgraded);
        else tex_zero_fill(upgraded);
    }
    id<MTL4ComputeCommandEncoder> b = copy_src ? blit() : nil;   // shared backing already contains the pixels; copying it onto itself would overlap; an invalid compressed family member is zeroed instead
    NSUInteger slices = base.textureType == MTLTextureType3D ? 1 : base.arrayLength * (base.textureType == MTLTextureTypeCube || base.textureType == MTLTextureTypeCubeArray ? 6 : 1);
    for (NSUInteger l = 0; copy_src && l < base.mipmapLevelCount; l++) {
        NSUInteger w = MAX(base.width >> l, 1u), h = MAX(base.height >> l, 1u), z = base.textureType == MTLTextureType3D ? MAX(base.depth >> l, 1u) : 1;
        if (base.textureType == MTLTextureType3D)
            enc_b_copy_texture(b, base, 0, l, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, z), upgraded, 0, l, MTLOriginMake(0, 0, 0));
        else for (NSUInteger s = 0; s < slices; s++)
            enc_b_copy_texture(b, base, s, l, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, 1), upgraded, s, l, MTLOriginMake(0, 0, 0));
    }
    tex_wf_note_id(upgraded);
    if ([holder isKindOfClass:[NvPkg class]]) {
        NvPkg *pkg = holder;
        id<MTLTexture> old = pkg->tex;
        pkg_replace_texture(pkg, upgraded);
        ua_upgrade(old, upgraded);
        defer_obj_release(old);
        own_epoch();
        // A sparse texture's view of the old one: bound whole until its next upload.
        if (pkg->view) { defer_obj_unref(pkg->view); pkg->view = nil; pkg->vbase = 0; }
        if (view) upgraded_view = pkg_tex_for(pkg, t, 0, 1);
    }
    else {
        // Every name of the old texture moves to the upgraded one: other serials sharing its storage (live in g_by_serial, finalized in g_ghost) and the sharing table. Only the asking serial moved before,
        // so the others kept reading the old copy while writes went to the new one, and the old texture stayed shared. Slots are replaced in place (no insert, so no table resize during the walk);
        // the old texture is retired once the submissions that used it complete, the view caches follow g_ser_gen (PR #107). An sRGB / linear twin's view is made again on the upgraded
        // texture first and published in the rename's hold (own_upgrade), so no reader finds the serial's old view once its parent has left the sharing table
        if (view) {
            upgraded_view = [upgraded newTextureViewWithPixelFormat:view.pixelFormat textureType:view.textureType levels:NSMakeRange(0, view.mipmapLevelCount) slices:NSMakeRange(0, upgraded.arrayLength) swizzle:view.swizzle];
            if (upgraded_view && own_view_is_direct(view)) own_view_mark_direct(upgraded_view);
            static int nview; if (nview++ < 4) MLOG("storage-sharing view ser=%llu made again on its upgraded parent (%d so far)", (unsigned long long)t->serial, nview);
            if (!upgraded_view) RED_ONCE(151, "cannot make the storage-sharing view ser=%llu again on its upgraded parent: it keeps the old storage", (unsigned long long)t->serial);
        }
        own_upgrade(base, upgraded, t->serial, view ? upgraded_view : (t->serial ? upgraded : nil));   // the serial tables, the pins and the sharing table, a new epoch (nvn_owner.m)
        ua_upgrade(base, upgraded);
        tu_upgrade(base, upgraded);
        defer_obj_release(base);
    }
    MLOG("texture upgraded to allow %s ser=%llu base format %lu → view format %lu (upgrades=%llu)", add & MTLTextureUsageShaderWrite ? "image writes" : add & MTLTextureUsageRenderTarget ? "render-target use" : "format views", t->serial, (unsigned long)base.pixelFormat, (unsigned long)view_pf, ++g_pfv_upgrades);
    return upgraded_view ? upgraded_view : upgraded;
}
static id<MTLTexture> tex_upgrade_pfv(const tex_t *t, id<MTLTexture> base, MTLPixelFormat view_pf) { return tex_upgrade(t, base, MTLTextureUsagePixelFormatView, view_pf); }
// Packaged texture upload: first take the stamp, then set read-only, then read the pool memory and deswizzle into a staging buffer, and blit into a new private texture.
// The stamp comes first: a write that faults while the pages are being protected gets a generation above it and leaves its page writable, and its bytes may land after
// the read; a stamp taken after the protect covered that generation, so the write and every later one to that page went unseen and the texture stayed stale
// (MacNativeGames a166602, missing letters in Tears of the Kingdom's glyph cache). The same order holds wherever a stamp is taken with a protect.
// Batching: uploads within one replay submission share one upload command buffer (compute encoder deswizzle + a unified blit), flushed before the replay command buffer is committed;
// the same queue executes in commit order ⇒ uploads are always finished before the first sample. Uploads outside a submission are flushed on the spot. The staging area is cut from 32 MB private blocks, held by the command buffer until completion.
static _Atomic uint64_t g_upload_ns;   // Cumulative time of deswizzle + upload encoding on the submit thread (timing instrumentation)
static _Atomic uint64_t g_upload_gpu_ns;
static id<MTL4CommandBuffer> g_up_cb;
static id<MTL4ComputeCommandEncoder> g_up_ce;
static int g_up_dispatched;
static _Atomic int g_up_alloc_busy[3];
// Waiting for upload batches to finish (g_up_pending, g_up_alloc_busy): up_complete broadcasts after updating them, so waiters sleep until then (they used to poll every 0.2–1 ms;
// Three Houses' loader calls QueueFinish after each resource, each one waited up to a millisecond late). The 10 ms timeout is only a safety net
static pthread_mutex_t g_up_wmu = PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t g_up_wcv = PTHREAD_COND_INITIALIZER;
static void up_wake(void) { pthread_mutex_lock(&g_up_wmu); pthread_cond_broadcast(&g_up_wcv); pthread_mutex_unlock(&g_up_wmu); }
static void up_complete(unsigned slot) {
    atomic_store(&g_up_alloc_busy[slot], 0);
    atomic_fetch_sub(&g_up_pending, 1);
    up_wake();
}
static dispatch_queue_t res_commit_q(void) {
    static dispatch_once_t once;
    static dispatch_queue_t queue;
    dispatch_once(&once, ^{
        queue = dispatch_queue_create("dm.nvn.res-commit", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INTERACTIVE, 0));
    });
    return queue;
}
static void up_wait_zero(_Atomic int *v, int site) {
    if (!atomic_load(v)) { if (ws_on()) ws_put(site, 0, 0); return; }
    uint64_t w0 = ws_t0();
    pthread_mutex_lock(&g_up_wmu);
    while (atomic_load(v)) { struct timespec dl; clock_gettime(CLOCK_REALTIME, &dl); dl.tv_nsec += 10000000; if (dl.tv_nsec >= 1000000000) { dl.tv_sec++; dl.tv_nsec -= 1000000000; } pthread_cond_timedwait(&g_up_wcv, &g_up_wmu, &dl); }
    pthread_mutex_unlock(&g_up_wmu);
    if (ws_on()) ws_put(site, w0, 1);
}
static unsigned g_up_seq;
#define UP_BLOCK_SIZE (32u * 1024u * 1024u)
// Each upload slot keeps its staging resident until its next batch (up_begin waits for the previous batch). Grow the first block to the slot's previous batch demand, not just its first texture:
// a small first texture followed by a large one otherwise allocates and retires a fresh 32 MB overflow every frame. Keep one overflow as well, at most 64 MB per slot / 192 MB across all three.
// Bursts beyond that budget and individual uploads larger than UP_BLOCK_SIZE still use temporary blocks, retired only after their GPU work. DM_NVN_UPLOAD_REUSE=0 keeps the original one-block policy.
#define UP_SLOT_BLOCK (4u * 1024u * 1024u)
static __strong id<MTLBuffer> g_up_slot_blk[3], g_up_slot_over[3]; static unsigned g_up_cur_slot;
static _Atomic uint64_t g_up_slot_held_bytes;
static void up_slot_held_sync(void) {
    uint64_t held = 0;
    for (unsigned s = 0; s < 3; s++) held += g_up_slot_blk[s].length + g_up_slot_over[s].length;
    atomic_store_explicit(&g_up_slot_held_bytes, held, memory_order_relaxed);
}
static size_t g_up_slot_want[3], g_up_batch_bytes; static int g_up_over_used;
static size_t g_up_src_bytes;   // page-rounded bytes of the open batch's zero-copy sources
static size_t up_src_budget(void) {
    static size_t bytes = SIZE_MAX;
    if (bytes == SIZE_MAX) {
        const char *e = getenv("DM_NVN_UPLOAD_SRC_MB");
        char *end;
        long long mb = e ? strtoll(e, &end, 10) : 0;
        bytes = mb > 0 && (unsigned long long)mb <= (SIZE_MAX >> 20) && !*end ? (size_t)mb << 20 : 0;
    }
    return bytes;
}
static int up_reuse(void) { static int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_UPLOAD_REUSE"); on = !e || atoi(e); } return on; }
static int up_retained(id<MTLBuffer> b, unsigned slot) { return b && (b == g_up_slot_blk[slot] || b == g_up_slot_over[slot]); }
static size_t up_slot_block_size(size_t demand) {
    size_t want = UP_SLOT_BLOCK;
    while (want < demand) want <<= 1;
    return want;
}

// Idle trimming defaults to 2000 ms on small working-set devices (< 6 GB: 8 GB Macs/iPhones, M1 iPads) and 0 elsewhere.
// An explicit DM_NVN_UPLOAD_IDLE_MS overrides the default; an explicit 0 disables trimming while still reporting the cache for A/B runs.
static uint64_t up_idle_default_ms(uint64_t working_set) { return small_working_set(working_set) ? 2000ull : 0ull; }
static int g_up_idle_report;
static uint64_t up_idle_period(void) {
    static int64_t ns = -1;
    if (ns < 0) {
        const char *e = getenv("DM_NVN_UPLOAD_IDLE_MS");
        if (e && *e) {
            g_up_idle_report = 1;
            char *end;
            int64_t ms = strtoll(e, &end, 10);
            ns = ms > 0 && ms <= INT64_MAX / 1000000 && !*end ? ms * 1000000 : 0;
        } else {
            uint64_t ms = up_idle_default_ms(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0);
            g_up_idle_report = ms > 0;
            ns = (int64_t)(ms * 1000000ull);
        }
    }
    return (uint64_t)ns;
}
typedef struct {
    uint64_t used_ns, overflow_ns, window_ns;
    size_t peak;
} up_idle_slot;
static up_idle_slot g_up_idle_slot[3];
static uint64_t g_up_idle_n, g_up_idle_bytes, g_up_blocks_new;

static void up_idle_drop(__strong id<MTLBuffer> *block) {
    if (!*block) return;
    g_up_idle_n++;
    g_up_idle_bytes += (*block).length;
    res_remove(*block);
    *block = nil;
    up_slot_held_sync();
}

static void up_idle_release(void) {
    uint64_t idle = up_idle_period();
    if (!g_up_idle_report || g_up_cb) return;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    uint64_t before = g_up_idle_n;
    for (unsigned s = 0; idle && s < 3; s++) {
        // Only the upload batch uses these blocks. Its feedback handler clears busy after GPU completion.
        up_idle_slot *age = &g_up_idle_slot[s];
        if (!age->used_ns || atomic_load(&g_up_alloc_busy[s])) continue;
        if (now - age->used_ns >= idle) {
            up_idle_drop(&g_up_slot_blk[s]);
            up_idle_drop(&g_up_slot_over[s]);
            g_up_slot_want[s] = 0;
            *age = (up_idle_slot){0};
            continue;
        }
        if (g_up_slot_over[s] && now - age->overflow_ns >= idle) up_idle_drop(&g_up_slot_over[s]);
        if (now - age->window_ns >= idle) {
            if (g_up_slot_blk[s].length > up_slot_block_size(age->peak)) up_idle_drop(&g_up_slot_blk[s]);
            g_up_slot_want[s] = age->peak;
            age->peak = 0;
            age->window_ns = now;
        }
    }
    // Commit the removals before this submission can allocate more GPU memory.
    if (g_up_idle_n != before) res_commit();
    static uint64_t said_ns;
    if (!said_ns || now - said_ns >= 30000000000ull || (!before && g_up_idle_n)) {
        said_ns = now;
        size_t held = 0;
        for (unsigned s = 0; s < 3; s++) held += g_up_slot_blk[s].length + g_up_slot_over[s].length;
        MLOG("upload staging: slots hold %zu MiB; %llu blocks allocated, %llu trimmed (%llu MiB total)", held >> 20,
             (unsigned long long)g_up_blocks_new, (unsigned long long)g_up_idle_n, (unsigned long long)(g_up_idle_bytes >> 20));
    }
}
typedef struct {
    __unsafe_unretained id<MTLBuffer> src;
    size_t off, row, image;
    MTLSize size;
    __unsafe_unretained id<MTLTexture> dst;   // Strongly referenced by g_up_texs until the flush is encoded
    NSUInteger slice, level;
    MTLOrigin at;   // where in the level (a sparse texture's tile, sparse_sync); 0 otherwise
    __unsafe_unretained id<MTLTexture> tsrc;   // the image is copied from this texture's same slice and level instead of from src (up_copy_add); kept by g_up_views
    uint8_t t2b, bar;   // t2b: the region `size` at `at` of tsrc's slice and level goes into src at off (row, image) instead (up_t2b_add); bar: behind a barrier after the copies before it
} up_blit;
static up_blit *g_up_blits; static int g_nup_blits, g_up_blitcap;
static NSMutableArray *g_up_texs, *g_up_views;   // Targets and temporary integer-write views kept through their upload
static id<MTLBuffer> g_up_block;
static size_t g_up_block_off, g_up_block_size;
static NSMutableArray *g_up_keep;
// Limit overflow staging per batch. The three upload slots bound in-flight
// batches through staging retirement; up_begin publishes queued commits before waiting for a slot. A single
// texture larger than the budget gets its own block (uploads are not tiled here).
static size_t g_up_staging_bytes;
#define UP_BATCH_BYTES (128u * 1024u * 1024u)


// The upload command buffer was discarded by the system (dropped along during GPU error recovery; the first frame on entering Travincal drops one every run): the objects of this batch of textures are built and the timestamps updated, but the content was never written in,
// and if the pool memory on the game side no longer changes it will never be re-uploaded. Record this batch of target textures, and the next time any of them is fetched treat it as dirty and re-upload once.
// DM_TEST_UP_LOST=<batch index> (for testing): treat that batch of uploads as dropped, to verify the re-upload path.
static _Atomic uint64_t g_up_lost_gen;   // batches dropped so far: a texture holding images copied from its predecessor (NvPkg part) cannot tell whether the drop reached them, and is uploaded whole
static NSHashTable *g_up_lost; static os_unfair_lock g_up_lost_lk = OS_UNFAIR_LOCK_INIT; static _Atomic int g_up_lost_n; static _Atomic uint64_t g_up_lost_redo;   // Weak-reference table: if a texture in the record is never fetched again and is released normally, this table does not keep it alive
static int up_lost_take(id tex) {   // This texture's upload was dropped: take it out of the record and return 1
    if (!tex) return 0; os_unfair_lock_lock(&g_up_lost_lk); int hit = [g_up_lost containsObject:tex]; if (hit) { [g_up_lost removeObject:tex]; atomic_store(&g_up_lost_n, (int)g_up_lost.allObjects.count); atomic_fetch_add(&g_up_lost_redo, 1); } os_unfair_lock_unlock(&g_up_lost_lk); return hit;
}
static void up_diag(void);
static void up_flush(void) {
    up_owner_check("up_flush");
    if (!g_up_cb) return;
    id<MTL4ComputeCommandEncoder> b = g_up_ce;
    if (g_nup_blits) {
        if (b) {
            if (g_up_dispatched) [b barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageBlit visibilityOptions:resource_vis()];
        } else {
            b = g_up_ce = [g_up_cb computeCommandEncoder];
            [b barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageDispatch | MTLStageBlit visibilityOptions:resource_vis()];
        }
        id<MTLTexture> from = nil;
        for (int i = 0; i < g_nup_blits; i++) {
            up_blit *x = &g_up_blits[i];
            if (x->bar) [b barrierAfterEncoderStages:MTLStageBlit beforeEncoderStages:MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
            if (x->t2b) { enc_b_copy_texture_buffer(b, x->tsrc, x->slice, x->level, x->at, x->size, x->src, x->off, x->row, x->image); continue; }
            if (!x->tsrc) { enc_b_copy_buffer_texture(b, x->src, x->off, x->row, x->image, x->size, x->dst, x->slice, x->level, x->at); continue; }
            // The source may be the target of this encoder's earlier copies (a texture uploaded and replaced within one batch)
            if (x->tsrc != from) { from = x->tsrc; [b barrierAfterEncoderStages:MTLStageBlit beforeEncoderStages:MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice]; }
            enc_b_copy_texture(b, x->tsrc, x->slice, x->level, MTLOriginMake(0, 0, 0), x->size, x->dst, x->slice, x->level, MTLOriginMake(0, 0, 0));
        }
    }
    if (b) { m4_end_local(b); g_up_ce = nil; }
    g_up_dispatched = 0;
    id<MTL4CommandBuffer> cb = g_up_cb;
    unsigned slot = (g_up_seq - 1) % 3;
    // Only this upload batch uses its overflow staging. Retire it on upload
    // completion, even when the main rendering submission is still being built.
    NSMutableArray *staging = g_up_keep;
    if (g_up_block && !up_retained(g_up_block, slot)) [staging addObject:g_up_block];
    NSMutableArray *views = g_up_views; g_up_views = nil;
    g_up_keep = nil; g_up_block = nil;
    g_up_block_off = g_up_block_size = g_up_staging_bytes = 0;
    NSMutableSet *targets = [NSMutableSet setWithArray:g_up_texs]; for (int i = 0; i < g_nup_blits; i++) if (g_up_blits[i].dst) [targets addObject:g_up_blits[i].dst];
    NSArray *dsts = targets.allObjects;
    static int lost_at = -2; static uint64_t batch_n; if (lost_at == -2) { const char *e = getenv("DM_TEST_UP_LOST"); lost_at = e ? atoi(e) : -1; } int fake_lost = dsts.count && lost_at > 0 && (int)++batch_n == lost_at;
    MTL4CommitOptions *o = [MTL4CommitOptions new];
    atomic_fetch_add(&g_up_pending, 1);
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) {
        if (f.error) { MLOG("[RED] upload command buffer execution error: %s", f.error.description.UTF8String); res_top_once(f.error); gpu_lost_check(f.error, "upload"); }
        if (f.error || fake_lost) {
            atomic_fetch_add(&g_up_lost_gen, 1);
            os_unfair_lock_lock(&g_up_lost_lk); if (!g_up_lost) g_up_lost = [NSHashTable weakObjectsHashTable]; for (id d in dsts) [g_up_lost addObject:d]; int n = (int)g_up_lost.allObjects.count; atomic_store(&g_up_lost_n, n); os_unfair_lock_unlock(&g_up_lost_lk);
            own_epoch();   // Make the view cache of every texture ID take the slow path once (on a cache hit tex_mtl is not passed through and this record is not seen)
            MLOG("%supload command buffer dropped: the %lu textures of this batch are marked unwritten and re-uploaded on next use (%d awaiting re-upload)", fake_lost ? "DM_TEST_UP_LOST: " : "", (unsigned long)dsts.count, n);
        }
        double g0 = f.GPUStartTime, g1 = f.GPUEndTime;
        if (gpu_time_valid(g0, g1)) atomic_fetch_add(&g_upload_gpu_ns, (uint64_t)((g1 - g0) * 1e9));
        @autoreleasepool { [views removeAllObjects]; }   // upload-only integer views share their targets' residency
        if (staging.count) {
            // Keep the slot busy through retirement to bound staging memory during a burst.
            // The feedback queue can run later completions while the worker waits for the commit lock.
            dispatch_async(res_commit_q(), ^{
                @autoreleasepool {
                    res_commit_retiring(staging);
                    [staging removeAllObjects];
                }
                up_complete(slot);
            });
        } else {
            up_complete(slot);
        }
    }];
    res_commit();
    cb_end(cb, nil);
    rec_commit_upload(cb, o);
    // Outside a submission nothing else hands the encode thread its current block until the next submission, so a batch flushed on the spot stayed a record and every wait for it
    // (nvnQueueFinish on any thread, up_begin on another) waited for that submission: hand it over now (from PR #141, which found the nvnQueueFinish half)
    if (!g_cb) rec_publish();
    if (up_reuse()) g_up_slot_want[slot] = MAX(g_up_slot_want[slot], g_up_batch_bytes);
    if (g_up_batch_bytes && up_idle_period()) {
        up_idle_slot *age = &g_up_idle_slot[slot];
        age->used_ns = clock_gettime_nsec_np(CLOCK_MONOTONIC);
        if (g_up_over_used) age->overflow_ns = age->used_ns;
        if (!age->window_ns) age->window_ns = age->used_ns;
        age->peak = MAX(age->peak, g_up_batch_bytes);
    }
    g_up_cb = nil;
    up_diag();
    g_nup_blits = 0;
    [g_up_texs removeAllObjects];
}

static void up_begin(void) {
    up_owner_check("up_begin");
    if (g_up_cb) return;
    unsigned slot = g_up_seq++ % 3;
    // The slot's last batch may still be only a commit record in the encode thread's current block (rec_commit_upload), which is handed over when it fills or the submission drains:
    // waiting without handing it over waited for a batch never committed. Little Nightmares II's first render passes zero-filled enough new targets to come round to a slot within one
    // block, and its RHI thread waited for good inside nvnQueueSubmitCommands (q_cb drains before it waits for the same reason)
    if (atomic_load(&g_up_alloc_busy[slot])) rec_publish();
    up_wait_zero(&g_up_alloc_busy[slot], WS_UPALLOC);
    atomic_store(&g_up_alloc_busy[slot], 1); g_up_cur_slot = slot;
    g_up_batch_bytes = g_up_src_bytes = 0; g_up_over_used = 0;
    [g_up_alloc4[slot] reset];
    g_up_cb = [g_dev newCommandBuffer];
    [g_up_cb beginCommandBufferWithAllocator:g_up_alloc4[slot]];
    g_up_ce = [g_up_cb computeCommandEncoder];
    [g_up_ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()];
    [g_up_ce setArgumentTable:g_up_ct];
    if (!g_up_texs) g_up_texs = [NSMutableArray array];
    if (!g_up_keep) g_up_keep = [NSMutableArray array];
}

// Diagnostic readout (low frequency; printed only when the block switch count changed and ≥ 1 second since the last line, at most 200 lines per game): how many times an upload batch ran out of staging block and switched blocks midway; GPU allocated, residency set object count, deferred-release queue length.
// If the old block is not retired on a switch it stays in the residency set and can never be freed, and "GPU allocated" climbs one block at a time with the switch count
static uint64_t g_up_swaps, g_up_swap_bytes; static NSHashTable *g_up_old;   // g_up_old: old blocks switched out (weak references); the diagnostic line counts how many are still alive
static void up_diag(void) { @autoreleasepool {
    // Weak-table enumeration autoreleases the buffers it finds. Do not keep
    // completed batches alive until the whole rendering submission ends.
    // Print a line when the block switch count changes; then one more line 5 seconds later (that batch's commit is long done and deferred retirement drained, so "GPU allocated" is the settled number)
    static uint64_t said_swaps = ~0ull, last_ns; static int lines, follow; uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    int chg = g_up_swaps != said_swaps, fol = follow && now - last_ns >= 5000000000ull; if ((!chg && !fol) || lines >= 200) return;
    if (chg && last_ns && now - last_ns < 1000000000ull) return; last_ns = now; said_swaps = g_up_swaps; lines++; follow = chg;
    unsigned long alive = 0, inres = 0; uint64_t abytes = 0; NSArray *olds = g_up_old.allObjects;
    os_unfair_lock_lock(&g_res_mu);
    unsigned long nres = (unsigned long)(g_res_objects.allObjects.count + g_tmp_res_objects.allObjects.count);
    for (id<MTLBuffer> o in olds) { alive++; abytes += o.length; inres += [g_res_objects containsObject:o]; }
    os_unfair_lock_unlock(&g_res_mu);
    pthread_mutex_lock(&g_deferred_mu); unsigned long ndef = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
    MLOG("upload staging blocks%s: %llu created in total, swapped within a batch %llu times (%llu MB of old blocks swapped out); swapped-out blocks still alive now %lu, %llu MB, still in the residency set %lu; GPU allocated %llu MB, residency set %lu objects, deferred-release queue %lu", fol && !chg ? " (settled)" : "",
         (unsigned long long)g_up_blocks_new, (unsigned long long)g_up_swaps, (unsigned long long)(g_up_swap_bytes >> 20), alive, (unsigned long long)(abytes >> 20), inres, (unsigned long long)(g_dev.currentAllocatedSize >> 20), nres, ndef);
} }
static id<MTLBuffer> up_alloc(size_t n, size_t *off) {
    size_t need = (n + 255u) & ~((size_t)255u);
    size_t extra = MAX(need, UP_BLOCK_SIZE);
    // This call starts one texture's upload: all prior deswizzles and copies are
    // complete records, so the batch can be split without ending the render pass.
    if (g_up_staging_bytes && (!g_up_block || need > g_up_block_size - g_up_block_off)
        && extra > UP_BATCH_BYTES - MIN(g_up_staging_bytes, UP_BATCH_BYTES)) {
        up_flush();
        up_begin();
    }
    g_up_batch_bytes += MIN(need, UP_BLOCK_SIZE - g_up_batch_bytes);   // demand saturates at one retained block
    if (!g_up_block && need <= UP_BLOCK_SIZE) {   // first allocation of the batch: the slot's own block, grown to the next power of two that holds it (a movie frame re-uploaded every frame, 8 MB in Link's Awakening)
        __strong id<MTLBuffer> *sb = &g_up_slot_blk[g_up_cur_slot];
        size_t demand = up_reuse() ? MAX(need, g_up_slot_want[g_up_cur_slot]) : need;
        size_t want = up_slot_block_size(demand);
        if (*sb && (*sb).length < want) { defer_obj_release(*sb); *sb = nil; up_slot_held_sync(); }   // the slot's previous batch has finished (up_begin waited for it)
        if (!*sb) { *sb = [g_dev newBufferWithLength:want options:MTLResourceStorageModePrivate]; if (!*sb) MDIE("failed to create the swizzled-upload staging block %#zx", want); res_add(*sb); g_up_blocks_new++; up_slot_held_sync(); }
        g_up_block = *sb; g_up_block_size = (*sb).length; g_up_block_off = 0;
        g_up_staging_bytes += (*sb).length;
    }
    if (!g_up_block || g_up_block_off + need > g_up_block_size) {
        // Block switch: the old block is still referenced by copy / decompress commands already recorded in this batch and cannot be freed on the spot; hand it to g_up_keep, to be retired later with the other staging after the flush commits (removed from the residency set on retire).
        // Previously g_up_block was simply replaced with the new block here: nobody retired the old block, yet it stayed in the residency set, so each extra block switch in an upload batch leaked one block (usually 32 MB) of GPU memory.
        // The old block and the "current block" retired at flush are two objects, so nothing is retired twice
        if (g_up_block) { g_up_swaps++; g_up_swap_bytes += g_up_block_size; if (!up_retained(g_up_block, g_up_cur_slot)) { @autoreleasepool { if (!g_up_old) g_up_old = [NSHashTable weakObjectsHashTable]; [g_up_old addObject:g_up_block]; } }
            if (!up_retained(g_up_block, g_up_cur_slot)) { if (!g_up_keep) g_up_keep = [NSMutableArray array]; [g_up_keep addObject:g_up_block]; } }
        if (up_reuse() && need <= UP_BLOCK_SIZE && !g_up_over_used) {
            __strong id<MTLBuffer> *sb = &g_up_slot_over[g_up_cur_slot];
            if (!*sb) { *sb = [g_dev newBufferWithLength:UP_BLOCK_SIZE options:MTLResourceStorageModePrivate]; if (!*sb) MDIE("failed to create the overflow staging block"); res_add(*sb); g_up_blocks_new++; up_slot_held_sync(); }
            g_up_block = *sb; g_up_block_size = (*sb).length; g_up_over_used = 1;
        } else {
            g_up_block_size = n > UP_BLOCK_SIZE ? need : UP_BLOCK_SIZE;
            g_up_block = [g_dev newBufferWithLength:g_up_block_size options:MTLResourceStorageModePrivate];
            res_add(g_up_block); g_up_blocks_new++;
        }
        if (!g_up_block) MDIE("failed to create the swizzled-upload staging block %#zx", g_up_block_size);
        g_up_staging_bytes += g_up_block_size;
        g_up_block_off = 0;
    }
    *off = g_up_block_off;
    g_up_block_off += need;
    return g_up_block;
}
// Memory pressure asked for a trim (mem_pressure_event): at a submission's start, on the submit thread, which owns the upload slots, before anything of the submission is encoded. What goes
// is what no frame needs and nothing waits for: the recycled render-target heaps waiting for a target (rh_trim_n), every packaged texture's spare (spare_trim), uploaded textures unused for
// 30 s (pkg_evict_idle; 5 s on critical pressure), the staging blocks of upload slots with no batch open or in flight, and completed deferred releases. Each trim is logged with what it freed and the system's free memory after it
enum { PKG_IDLE_DS = 300, PKG_IDLE_CRIT_DS = 50, PKG_SWEEP_DS = 100, BUDGET_TRIM_CRIT_DS = 10,
       TU_IDLE_WARN_DS = 5, TU_IDLE_CRIT_DS = 2, TU_ALIAS_IDLE_CRIT = 2 };   // deciseconds: 30 s normal/warn, 5 s critical uploaded-texture cutoffs; 10 s warn / 1 s critical budget-trim cooldowns; 0.5 s warn / 0.2 s critical (2-frame) drawn-over render-target cutoffs
static const uint64_t CRIT_DRAIN_MIN_BYTES = 32ull << 20;   // minimum pending deferred GPU bytes to justify a bounded GPU wait inside critical mem_trim
static const uint64_t CRIT_DRAIN_WAIT_NS = 2000000000ull;   // 2 s cap on critical mem_trim GPU drain so a swap-slowed submission completes before the next alloc OOMs, while a gated/external event cannot hang
static uint64_t pkg_evict_idle(uint32_t idle_ds, unsigned *n_out);
static uint64_t gmem_pool_trim(uint64_t idle, unsigned *n_out);
static own_dead_stats tu_pass_pressure(int critical);
static int tu_mode(void);
static dispatch_queue_t mp_census_queue(void) {
    static dispatch_queue_t q; static dispatch_once_t once;
    dispatch_once(&once, ^{ q = dispatch_queue_create("dm.mem_census", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0)); });
    return q;
}
static _Atomic int g_mp_census_busy;
static void mp_census_drain(void) { dispatch_sync(mp_census_queue(), ^{}); }
static void mem_trim_reclaim(unsigned *rn_io, uint64_t *rb_io) {
    defer_drain_wait();
    res_commit();   // drops g_res_q refs so drained textures dealloc and return their placement heaps via rh_wait
    unsigned rn = 0; uint64_t rb = rh_trim_n(1, &rn);
    if (rn) { *rn_io += rn; *rb_io += rb; res_commit(); }
}
static void mem_trim(void) {
    int lv = atomic_exchange(&g_mp_want, 0);
    int from_budget = 0;
    uint64_t ws = g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0;
    if (!lv && mp_act_level()) {
        int bp = res_budget_pressure(res_alloc_bytes_total(), ws);
        // Hysteresis: reset g_budget_trim_lv only below 75% (bp == 0) so oscillating across 85% does not bypass the 10 s warn cooldown every frame;
        // escalating from warn (85%, bp==2) to critical (92%, bp==3) still bypasses the 10 s cooldown, and critical re-trims up to once per second.
        if (bp == 0) g_budget_trim_lv = 0;
        else if (bp >= 2) {
            uint32_t cd = bp >= 3 ? BUDGET_TRIM_CRIT_DS : PKG_SWEEP_DS;
            int escalated = bp > g_budget_trim_lv;
            if (!g_budget_trim_last || escalated || g_tu_now < g_budget_trim_last || g_tu_now - g_budget_trim_last >= cd) {
                g_budget_trim_last = g_tu_now;
                g_budget_trim_lv = bp;
                lv = bp >= 3 ? 2 : 1;
                from_budget = 1;
            }
        }
    }
    if (!lv) return;
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    static uint64_t g_mp_census_ns;
    // Run the diagnostic census off the submit thread (res_top + mem_census take ~200 ms with ~10,000 residency objects); rate-limit to 30 s on OS pressure warnings and 5 min on periodic residency-budget trims.
    uint64_t census_iv = from_budget ? 300000000000ull : 30000000000ull;
    if ((!g_mp_census_ns || t0 - g_mp_census_ns >= census_iv) && !atomic_exchange_explicit(&g_mp_census_busy, 1, memory_order_acq_rel)) {
        g_mp_census_ns = t0;
        dispatch_async(mp_census_queue(), ^{
            res_top("[mem] memory pressure");
            mem_census("[mem] memory pressure");
            atomic_store_explicit(&g_mp_census_busy, 0, memory_order_release);
        });
    }
    // Evict drawn-over render targets before draining deferred releases and flushing waiting recycled heaps, so bursts of dynamic-resolution targets over virtual pools do not outrun TU_IDLE (3 s) and TU_MAX (256/s).
    own_dead_stats tu_st = sw_on(tu_mode()) ? tu_pass_pressure(lv >= 2) : (own_dead_stats){0};
    unsigned sn = 0; uint64_t sb = spare_trim(1, &sn);   // every packaged texture's spare (NvPkg)
    movie_trim(1);   // idle direct-upload movie staging buffers
    wt_trim(1);      // idle WriteTexels sub-region staging slabs
    uint32_t idle_ds = lv >= 2 ? PKG_IDLE_CRIT_DS : PKG_IDLE_DS;
    unsigned en = 0; uint64_t eb = pkg_evict_idle(idle_ds, &en);   // uploaded textures idle for 30 s (5 s on critical pressure)
    g_sweep_last = g_tu_now;   // pkg_sweep runs right after mem_trim; avoid a back-to-back scan on the same submission
    unsigned gn = 0; uint64_t gb = geo_big_trim(0, &gn);   // completed geometry scratch blocks waiting in the pool
    unsigned gmn = 0; uint64_t gmb = gmem_pool_trim(0, &gmn); (void)gmn; (void)gmb;   // completed raw global memory pool tables waiting in the pool
    unsigned qn = 0; uint64_t qb = ubq_trim(0, &qn); (void)qn; (void)qb;   // idle submit-time uniform snapshot slabs
    unsigned bn = 0; uint64_t bb = b2tq_trim(0, &bn); (void)bn; (void)bb;   // idle submit-time B2T snapshot slabs
    unsigned sbn = 0; uint64_t sbb = sbq_trim(0, &sbn); (void)sbn; (void)sbb;   // idle submit-time compute SSBO snapshot slabs
    { uint64_t nvn_shadow_trim(uint64_t, uint64_t, uint64_t); (void)nvn_shadow_trim(g_done, g_sub_serial, 0); }   // completed sparse shadow page snapshots
    unsigned un = 0; uint64_t ub = 0;
    for (unsigned s = 0; s < 3; s++) {
        if ((g_up_cb && s == g_up_cur_slot) || atomic_load(&g_up_alloc_busy[s])) continue;   // a batch open in this slot or still on the GPU
        __strong id<MTLBuffer> *bs[2] = {&g_up_slot_blk[s], &g_up_slot_over[s]};
        int dropped = 0;
        for (int k = 0; k < 2; k++) if (*bs[k] && *bs[k] != g_up_block) { un++; ub += (*bs[k]).length; defer_obj_release(*bs[k]); *bs[k] = nil; dropped = 1; }
        if (dropped) { g_up_slot_want[s] = 0; g_up_idle_slot[s] = (up_idle_slot){0}; }
    }
    if (un) up_slot_held_sync();
    uint32_t pn = lv >= 2 ? pso_cache_pressure_trim(1) : 0; (void)pn;
    pthread_mutex_lock(&g_deferred_mu); unsigned long d0 = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
    unsigned rn = 0; uint64_t rb = 0;
    mem_trim_reclaim(&rn, &rb);
    // At critical pressure (>=92% residency or OS critical), if residency is still at critical and meaningful deferred releases sit behind in-flight GPU work
    // (<= g_fence), wait for those submissions to finish so evicted render targets, placement heaps, and packages actually leave g_res before the next submission allocates and hits OOM.
    uint64_t cur_fence = atomic_load_explicit(&g_fence, memory_order_acquire);
    uint64_t wait_f = 0, pend_bytes = 0;
    CFMutableSetRef seen_heaps = NULL;
    Class pkg_cls = [NvPkg class];
    pthread_mutex_lock(&g_deferred_mu);
    unsigned long d1 = (unsigned long)g_deferred.count;
    if (lv >= 2 && cur_fence && (!from_budget || res_budget_pressure(res_alloc_bytes_total(), ws) >= 3)) {
        uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
        for (NvDeferredRelease *d in g_deferred) {
            if (d->fence <= done || d->fence > cur_fence || d->keep_resident) continue;
            id obj = d->object;
            if (!obj) continue;
            if ([obj conformsToProtocol:@protocol(MTLResource)]) {
                uint64_t b = res_bytes(obj);
                if (b) {
                    pend_bytes += b;
                    if (d->fence > wait_f) wait_f = d->fence;
                } else if ([obj conformsToProtocol:@protocol(MTLTexture)]) {
                    // res_bytes returns 0 for heap-backed textures so residency sums never double-count the heap; in g_deferred the texture's
                    // dealloc returns its placement heap (NvRecycledHeap / NvImageHeap) to rh_wait -> rh_trim_n, so count each unique placement heap once.
                    id<MTLTexture> t = (id<MTLTexture>)obj;
                    id<MTLHeap> h = !t.parentTexture && !t.buffer && !t.isSparse ? t.heap : nil;
                    if (h && h.type == MTLHeapTypePlacement) {
                        const void *hk = (__bridge const void *)h;
                        if (!seen_heaps) seen_heaps = CFSetCreateMutable(NULL, 0, NULL);
                        if (!seen_heaps || !CFSetContainsValue(seen_heaps, hk)) {
                            if (seen_heaps) CFSetAddValue(seen_heaps, hk);
                            pend_bytes += h.allocatedSize ? h.allocatedSize : h.size;
                        }
                        if (d->fence > wait_f) wait_f = d->fence;
                    }
                }
            } else if (object_getClass(obj) == pkg_cls) {
                NvPkg *pk = (NvPkg *)obj;
                uint64_t b = (pk->tex ? res_bytes(pk->tex) : 0) + (pk->spare ? res_bytes(pk->spare) : 0);
                if (b) {
                    pend_bytes += b;
                    if (d->fence > wait_f) wait_f = d->fence;
                }
            }
        }
    }
    pthread_mutex_unlock(&g_deferred_mu);
    if (seen_heaps) CFRelease(seen_heaps);
    if (wait_f && pend_bytes >= CRIT_DRAIN_MIN_BYTES) {
        if (on_sub_thread()) rec_publish();
        int waited = mtl_wait_at(wait_f, CRIT_DRAIN_WAIT_NS, WS_DIAG);
        if (waited && !g_cb) {
            if (atomic_load_explicit(&g_dead_span_n, memory_order_acquire))
                vspan_drain_ex(0, 0, 1);
            else if (atomic_load_explicit(&g_big_retire_n, memory_order_acquire) &&
                     atomic_load_explicit(&g_done, memory_order_acquire) >= atomic_load_explicit(&g_fence, memory_order_acquire)) {
                up_wait_zero(&g_up_pending, WS_DIAG);
                big_retired_chunks_flush_ex(1);
            }
        }
        mem_trim_reclaim(&rn, &rb);
        pthread_mutex_lock(&g_deferred_mu); d1 = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
    }
    atomic_fetch_add(&g_mp_trims, 1); atomic_fetch_add(&g_mp_freed, rb + sb + eb + gb + ub + tu_st.standalone_bytes);
    sys_mem_t m = sys_mem(); char snap_s[40]; snap_res_note(snap_s, sizeof snap_s);
    MLOG("[mem] memory pressure trim (%s): recycled render-target heaps %u, %llu MB; drawn-over render targets %u, %llu MB; packaged textures' spares %u, %llu MB; uploaded textures idle %u s %u, %llu MB (of %u packages: used lately %u, placed / heap %u, GPU-written %u, held %u); geometry scratch %u, %llu MB; upload staging blocks %u, %llu MB (freed when their submission completes); deferred releases drained %lu, still waiting for the GPU %lu; %.1f ms; system free %llu MB, wired %llu MB, residency set %llu MB%s",
         from_budget ? (lv == 2 ? "residency budget critical" : "residency budget") : (lv == 2 ? "critical" : "warn"), rn, (unsigned long long)(rb >> 20), tu_st.n, (unsigned long long)(tu_st.bytes >> 20), sn, (unsigned long long)(sb >> 20), idle_ds / 10, en, (unsigned long long)(eb >> 20), g_evict_why[0], g_evict_why[1], g_evict_why[2], g_evict_why[3], g_evict_why[4], gn, (unsigned long long)(gb >> 20), un, (unsigned long long)(ub >> 20), d0 > d1 ? d0 - d1 : 0, d1, (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1e6,
         (unsigned long long)m.free, (unsigned long long)m.wired, (unsigned long long)(res_alloc_bytes_without_snapshots() >> 20), snap_s);
}

// Deswizzle parameter blocks and sparse page tables: cut sequentially from a 64 KB (or larger) shared-storage block; a full block is replaced by a new one, and the old block is released lazily by fence
static id<MTLBuffer> g_up_pblock; static size_t g_up_pblock_off;
static id<MTLBuffer> up_shared_alloc(size_t n, size_t *off) {
    size_t need = (n + 63u) & ~((size_t)63u);
    if (!g_up_pblock || g_up_pblock_off + need > g_up_pblock.length) {
        if (g_up_pblock) defer_obj_release(g_up_pblock);
        size_t len = MAX(need, (size_t)(64 << 10));
        g_up_pblock = [g_dev newBufferWithLength:len options:MTLResourceStorageModeShared];
        if (!g_up_pblock) MDIE("failed to create the deswizzle parameter block");
        res_add(g_up_pblock); g_up_pblock_off = 0;
    }
    *off = g_up_pblock_off; g_up_pblock_off += need;
    return g_up_pblock;
}
static id<MTLBuffer> up_param_alloc(size_t *off) { return up_shared_alloc(128, off); }
static void up_blit_add_at(id<MTLBuffer> src, size_t off, size_t row, size_t image, MTLSize size,
                           id<MTLTexture> dst, NSUInteger slice, NSUInteger level, MTLOrigin at) {
    if (g_nup_blits == g_up_blitcap) {
        g_up_blitcap = g_up_blitcap ? g_up_blitcap * 2 : 256;
        g_up_blits = realloc_or_die(g_up_blits, g_up_blitcap * sizeof *g_up_blits, "the upload blits");
    }
    g_up_blits[g_nup_blits++] = (up_blit){src, off, row, image, size, dst, slice, level, at, nil};
}
// A region of a texture into a buffer in the upload batch, behind a barrier (it may read what the batch's earlier copies wrote); the buffer→texture copy that reads it next goes
// behind one too (up_blit_add_at, then .bar). Compressed alias pairs fill a side from the other with these (bcp_up_blocks)
static void up_t2b_add(id<MTLTexture> src, NSUInteger slice, NSUInteger level, MTLOrigin at, MTLSize size, id<MTLBuffer> dst, size_t off, size_t row, size_t image) {
    up_blit_add_at(dst, off, row, image, size, nil, slice, level, at);
    up_blit *x = &g_up_blits[g_nup_blits - 1]; x->tsrc = src; x->t2b = 1; x->bar = 1;
    if (!g_up_views) g_up_views = [NSMutableArray array];
    [g_up_views addObject:src];
}
static void up_copy_add(id<MTLTexture> src, MTLSize size, id<MTLTexture> dst, NSUInteger slice, NSUInteger level) {
    up_blit_add_at(nil, 0, 0, 0, size, dst, slice, level, MTLOriginMake(0, 0, 0));
    g_up_blits[g_nup_blits - 1].tsrc = src;
    if (!g_up_views) g_up_views = [NSMutableArray array];
    if (g_up_views.lastObject != src) [g_up_views addObject:src];
}
static void up_blit_add(id<MTLBuffer> src, size_t off, size_t row, size_t image, MTLSize size,
                        id<MTLTexture> dst, NSUInteger slice, NSUInteger level) { up_blit_add_at(src, off, row, image, size, dst, slice, level, MTLOriginMake(0, 0, 0)); }

static id<MTLTexture> pkg_upload_(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse, MTLTextureUsage keep, id<MTLTexture> prev, const NvPkg *prev_pk, const void *span, uint64_t since, unsigned *taken);
static uint64_t g_direct_uploads, g_direct_dispatches;
int nvn_host_readable(uint64_t a, uint64_t n);   // hle_nvn.c: guest memory and sparse pools
uint64_t nvn_sparse_gen(void); uint64_t nvn_sparse_copy(const void *pool, void *dst, uint64_t a, uint64_t n); int nvn_sparse_notes(uint64_t *seen, uint64_t (*out)[2], int max);
uint64_t nvn_sparse_shadow_gen(void); int nvn_sparse_shadow_notes(uint64_t *seen, uint64_t (*out)[2], int max); int nvn_sparse_shadow_since(const void *pool, uint64_t a, uint64_t n, uint64_t stamp);
int nvn_sparse_pages(const void *pool, uint64_t a, uint64_t n, const uint8_t **out);
// A texture of a sparse pool uploaded whole (pkg_upload_) is its storage as the pool's page table maps it: the physical memory behind each 4 KB page, 0 where nothing is mapped. The GPU
// reads and writes it there through a table of each page's GPU address, so that both happen in the queue's order. A copy into such a texture, a clear or a render pass writes that
// memory (gsb_swz), as the hardware's does, and the upload batch deswizzles it through that table after earlier work. Gathered on the CPU when the upload
// was encoded, a later upload read the memory before an earlier command buffer's write reached it, and none was stored there at all: Densha de GO!! Hashiro Yamanote Line fills the
// finer levels of 117 sparse 512x512 ASTC 6x6 textures with buffer-to-texture copies, and each upload after a mapping change put back the zeros of its storage (magenta, GitHub #2350).
// The table of the pages over [va, va + n), from page va >> 12 on, into pt (sp_pages_n entries): → 1, or 0 when a mapped page lies in memory the GPU cannot address (the caller then
// keeps the CPU's way). Each run of consecutive physical pages is looked up once (mtl_gpu_addr makes its pool resident)
static uint64_t sp_pages_n(uint64_t va, uint64_t n) { return ((va + n + 0xFFF) >> 12) - (va >> 12); }
// The physical memory GPU writes were stored into (gsb_swz), by the main command buffer that stores it (g_fence + 1 when encoded): an upload that gathers a sparse texture on the CPU (a
// format the GPU deswizzle does not take, DM_NVN_ZBLOCK) reads that memory when it is encoded, not in the queue's order, so it waits for the stores into the memory behind it
// (sp_store_wait). A ring: a store pushed out while its command buffer may still run leaves its fence for every such upload (g_sps_lost)
enum { SPS_N = 256 };
static struct { uint64_t lo, hi, fence; } g_sps[SPS_N]; static unsigned g_nsps; static uint64_t g_sps_lost;
static void sps_note(uint64_t lo, uint64_t n) {
    uint64_t f = g_fence + 1, i = g_nsps % SPS_N;
    if (g_nsps >= SPS_N && g_sps[i].fence > g_done && g_sps[i].fence > g_sps_lost) g_sps_lost = g_sps[i].fence;
    g_sps[i].lo = lo; g_sps[i].hi = lo + n; g_sps[i].fence = f; g_nsps++;
}
static id<MTLBuffer> up_big_src(uint64_t addr, uint64_t len, uint64_t *off, int may_split);
// A gather reads the physical memory behind a texture once: through zero-copy buffers that the open upload batch holds and retires (up_big_src), not through the pools' own buffers, which
// mtl_gpu_addr puts into the residency set for good, committed on the spot (pool_res). Resident Evil 4 had 148 pools and 777 MB wired that way by the forest, against 8 and 52 MB with
// the CPU gather (issue #2350). Its pages lie scattered through the pools: a buffer per run of pages made 193,000 in 5 minutes, residency commits 2.4 s against 0.9 s while it loaded;
// a buffer over each whole pool, made again in each batch, wired 2 to 3 times the bytes of the runs in the forest. So the pages are sorted by address and taken in spans across gaps of up
// to SP_GAP (a buffer costs about what 1 MB of wiring does in a residency commit), and a buffer the batch already holds over a span is used again. A pool already resident is read
// through its own buffer (mtl_gpu_addr)
enum { SP_GAP = 1u << 20, SP_SRC_N = 256 };
static struct { uintptr_t a, b; __unsafe_unretained id<MTLBuffer> buf; } g_sp_src[SP_SRC_N]; static int g_nsp_src; static unsigned g_sp_src_seq;   // this batch's (g_up_seq); g_up_keep holds them
static int sp_src_gpu(uint64_t a, uint64_t len, uint64_t *g) {
    if (g_sp_src_seq != g_up_seq) { g_nsp_src = 0; g_sp_src_seq = g_up_seq; }
    for (int k = 0; k < g_nsp_src; k++) if (a >= g_sp_src[k].a && a + len <= g_sp_src[k].b) { *g = g_sp_src[k].buf.gpuAddress + (a - g_sp_src[k].a); return 1; }
    uint64_t o; void *b; id<MTLBuffer> u = up_big_src(a, len, &o, 0);   // every source the sparse gather's page table names must stay in this batch
    if (!u) return mtl_gpu_addr(a, len, &b, &o, g);
    if (g_nsp_src < SP_SRC_N) { g_sp_src[g_nsp_src].a = a - o; g_sp_src[g_nsp_src].b = a - o + u.length; g_sp_src[g_nsp_src++].buf = u; }
    *g = u.gpuAddress + o; return 1;
}
typedef struct { uint64_t p, k; } sp_pg;   // a mapped page's physical address and its index in the table
static int sp_pg_cmp(const void *x, const void *y) { uint64_t a = ((const sp_pg *)x)->p, b = ((const sp_pg *)y)->p; return (a > b) - (a < b); }
// The GPU addresses of the pages of [va, va + n) in a sparse pool into pt (0: unmapped, or memory the GPU cannot address); 0 if any mapped page is in such memory. A gather's table
// names buffers of the upload batch it is built in, and runs in that batch
static int sp_pages_gpu(const void *pool, uint64_t va, uint64_t n, uint64_t *pt, int wrote) {   // wrote: the GPU writes the pages (sbw_note each run)
    uint64_t np = sp_pages_n(va, n); const uint8_t **ph = malloc((size_t)np * sizeof *ph);
    if (!ph) MDIE("sparse page table of %llu pages", (unsigned long long)np);
    int ok = nvn_sparse_pages(pool, va & ~0xFFFull, np << 12, ph);
    if (!ok) memset(pt, 0, (size_t)np * sizeof *pt);
    if (ok && wrote) for (uint64_t i = 0; i < np;) {
        if (!ph[i]) { pt[i++] = 0; continue; }
        uint64_t j = i + 1; while (j < np && ph[j] == ph[j - 1] + 0x1000) j++;
        void *b; uint64_t o, g;
        sbw_note((uint64_t)(uintptr_t)ph[i], (j - i) << 12, SBW_GPU); sps_note((uint64_t)(uintptr_t)ph[i], (j - i) << 12);
        if (mtl_gpu_addr((uint64_t)(uintptr_t)ph[i], (j - i) << 12, &b, &o, &g)) { for (uint64_t k = i; k < j; k++) pt[k] = g + ((k - i) << 12); i = j; continue; }
        for (; i < j; i++) { pt[i] = mtl_gpu_addr((uint64_t)(uintptr_t)ph[i], 0x1000, &b, &o, &g) ? g : 0; ok &= pt[i] != 0; }   // a run over two pools
    } else if (ok) {
        sp_pg *v = malloc((size_t)np * sizeof *v); uint64_t m = 0;
        if (!v) MDIE("sparse page list of %llu pages", (unsigned long long)np);
        for (uint64_t k = 0; k < np; k++) { pt[k] = 0; if (ph[k]) { v[m].p = (uint64_t)(uintptr_t)ph[k]; v[m++].k = k; } }
        qsort(v, (size_t)m, sizeof *v, sp_pg_cmp);
        for (uint64_t i = 0, j, g; i < m; i = j) {
            for (j = i + 1; j < m && v[j].p <= v[j - 1].p + 0x1000 + SP_GAP; j++) {}
            if (sp_src_gpu(v[i].p, v[j - 1].p + 0x1000 - v[i].p, &g)) { for (uint64_t x = i; x < j; x++) pt[v[x].k] = g + (v[x].p - v[i].p); continue; }
            for (uint64_t x = i, e; x < j; x = e) {   // the span lies over two pools: its runs, then their pages
                for (e = x + 1; e < j && v[e].p <= v[e - 1].p + 0x1000; e++) {}
                if (sp_src_gpu(v[x].p, v[e - 1].p + 0x1000 - v[x].p, &g)) { for (uint64_t y = x; y < e; y++) pt[v[y].k] = g + (v[y].p - v[x].p); continue; }
                for (uint64_t y = x; y < e; y++) { if (sp_src_gpu(v[y].p, 0x1000, &g)) pt[v[y].k] = g; else ok = 0; }
            }
        }
        free(v);
    }
    free(ph);
    if (!ok) RED_ONCE(171, "a page mapped in a sparse pool lies in memory the GPU cannot address: its textures are gathered on the CPU, and GPU writes into them stay out of their storage");
    return ok;
}
// Before a CPU gather of t: the last command buffer that stores into the physical memory behind it, waited for (g_sps)
static void sp_store_wait(const tex_t *t) {
    uint64_t done = g_done, f = g_sps_lost > done ? g_sps_lost : 0, n = g_nsps < SPS_N ? g_nsps : SPS_N, live = 0;
    for (uint64_t i = 0; i < n; i++) live |= g_sps[i].fence > done;
    if (!live && !f) return;
    uint64_t va = (uint64_t)(uintptr_t)t->mem, np = sp_pages_n(va, t->L.size); const uint8_t **ph = malloc((size_t)np * sizeof *ph);
    if (!ph) MDIE("sparse page table of %llu pages", (unsigned long long)np);
    if (nvn_sparse_pages(t->pool, va & ~0xFFFull, np << 12, ph))
        for (uint64_t k = 0; k < np; k++) if (ph[k]) { uint64_t a = (uint64_t)(uintptr_t)ph[k];
            for (uint64_t i = 0; i < n; i++) if (g_sps[i].fence > done && g_sps[i].fence > f && a < g_sps[i].hi && g_sps[i].lo < a + 0x1000) f = g_sps[i].fence; }
    free(ph);
    if (f <= done) return;
    if (f > g_fence) { RED_ONCE(172, "a texture of a sparse pool gathered on the CPU while the command buffer being encoded stores a GPU write into that pool: the upload may lack it"); return; }
    if (on_sub_thread()) rec_publish();   // a commit may still be a record in the encode thread's block (mtl_finish_gpu_at)
    mtl_wait_at(f, UINT64_MAX, WS_UPALLOC);
}
int nvn_sparse_since(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp); int nvn_sparse_dirty_info(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp, uint32_t out[5]); int nvn_sparse_protect(const void *pool, uint64_t a, uint64_t n); int nvn_sparse_mapped(const void *pool, uint64_t a, uint64_t n);
static uint64_t g_up_cpu_count;   // CPU fallback uploads in pkg_upload_ (for DM_NVN_REUPLOADS=1 diagnostics)
static int g_up_sparse_untracked;   // submit thread only: last sparse pkg_upload_ saw an untracked physical run
// reuse: a texture of the same description, idle on the GPU, to upload into instead of a new one; keep: usage the texture it replaces was upgraded to (tex_upgrade), which the new one
// is made with: a texture drawn into and re-uploaded (a CPU write into one the game renders into) was made without render-target use again and upgraded at its next attachment, a
// second texture and a copy of every level for each re-upload, and its spare (of other usage) was never reused
// prev: the texture this upload replaces, made of the same storage as it was at stamp `since` (span: its tracked range). Only the images written since are read from guest memory
// (pkg_written); the others are copied from prev on the GPU, *taken of them (0: read whole)
static id<MTLTexture> pkg_upload_with_pk(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse, MTLTextureUsage keep, id<MTLTexture> prev, const NvPkg *prev_pk, const void *span, uint64_t since, unsigned *taken) {
    struct timespec a, b; clock_gettime(CLOCK_MONOTONIC, &a);
    if (taken) *taken = 0;
    b2b_before_texture_upload(t);
    id<MTLTexture> r = pkg_upload_(t, stamp, reuse, keep, prev, prev_pk, span, since, taken);
    clock_gettime(CLOCK_MONOTONIC, &b); uint64_t d_ = (uint64_t)((b.tv_sec - a.tv_sec) * 1000000000ll + b.tv_nsec - a.tv_nsec);
    atomic_fetch_add(&g_upload_ns, d_); g_up_total_ns += d_;
    return r;
}
static id<MTLTexture> pkg_upload(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse, MTLTextureUsage keep, id<MTLTexture> prev, const void *span, uint64_t since, unsigned *taken) {
    return pkg_upload_with_pk(t, stamp, reuse, keep, prev, NULL, span, since, taken);
}
uint64_t mtl_upload_ns_take(void) { return atomic_exchange(&g_upload_ns, 0); }
uint64_t mtl_upload_gpu_ns_take(void) { return atomic_exchange(&g_upload_gpu_ns, 0); }
void mtl_create_stats(uint64_t *lib, uint64_t *pso) { *lib = g_bp_lib_n; *pso = g_bp_pso_n; }
void mtl_create_ns(uint64_t *lib_ns, uint64_t *pso_ns) { *lib_ns = g_bp_lib_ns; *pso_ns = g_bp_pso_ns; }   // Cumulative time spent synchronously creating shader libraries / pipelines on the spot (the long-frame log takes the per-frame difference)
uint64_t mtl_upload_bytes(void) { return g_bp_up_bytes; }   // Cumulative texture upload bytes
// Diagnostic DM_NVN_ZBLOCK=1: all-zero 16-byte blocks of each ASTC texture uploaded on the CPU, per level (an all-zero ASTC block decodes as the error colour, magenta). tex_mtl_ logs
// a texture whose bound levels hold any (zb_report), with each level's zero blocks, its total and whether all its pages are mapped (sparse pools)
static int zblock_on(void) { static int v = -1; if (v < 0) { v = getenv("DM_NVN_ZBLOCK") != NULL; if (v) MLOG("DM_NVN_ZBLOCK: counting all-zero blocks of ASTC textures at upload (diagnostic)"); } return v; }
static uint64_t g_zb_ser; static uint32_t g_zb[16], g_zb_tot[16]; static int g_zb_n;
static void zb_report(const tex_t *t, unsigned base, const char *why) {
    if (!zblock_on() || g_zb_ser != t->serial) return;
    int bad = 0; for (int l = (int)base; l < g_zb_n; l++) bad |= g_zb[l] != 0;
    g_zb_ser = 0; if (!bad) return;
    static int nl; if (nl++ >= 400) return;
    char b[512]; size_t o = 0; int sp = t->pool && nvn_sparse_pool(t->pool);
    for (int l = 0; l < g_zb_n && o < sizeof b - 48; l++) { uint64_t lo = nvn_tex_level_offset(&t->d, (unsigned)l), hi = l + 1 < (int)t->d.levels ? nvn_tex_level_offset(&t->d, (unsigned)l + 1) : t->L.size;
        o += (size_t)snprintf(b + o, sizeof b - o, " L%d %u/%u%s", l, g_zb[l], g_zb_tot[l], sp ? (nvn_sparse_mapped(t->pool, (uint64_t)(uintptr_t)t->mem + lo, hi - lo) ? "" : " unmapped") : ""); }
    MLOG("[zb] %s ser=%llu format %#x %ux%u levels %u flags %#x mem=%p size %#llx sparse %d bound from level %u frame %llu:%s", why, (unsigned long long)t->serial, t->d.format, t->d.width, t->d.height, t->d.levels,
         t->d.flags, t->mem, (unsigned long long)t->L.size, sp, base, (unsigned long long)atomic_load(&g_cur_frame), b);
    const char *dir = getenv("DM_NVN_ZBLOCK"); static int nd; static uint64_t seen[16];   // DM_NVN_ZBLOCK=<folder>: also the raw storage of the first such texture of each format and size (up to 16), zb_<serial>.bin (unmapped pages as 0)
    uint64_t kind = (uint64_t)t->d.format << 48 | (uint64_t)t->d.width << 24 | t->d.height; int dup = 0; for (int i = 0; i < nd; i++) dup |= seen[i] == kind;
    if (dir && dir[0] == '/' && nd < 16 && !dup) { seen[nd] = kind; uint64_t n = sp ? MAX(t->L.size, 2u << 20) : t->L.size; uint8_t *m = malloc(n); char fp[1024]; FILE *f;   // a sparse texture: 2 MB, and zbm_<serial>.bin a byte per 4 KB page (1 mapped)
        if (m) { if (sp) nvn_sparse_copy(t->pool, m, (uint64_t)(uintptr_t)t->mem, n); else memcpy(m, t->mem, n);
            snprintf(fp, sizeof fp, "%s/zb_%llu.bin", dir, (unsigned long long)t->serial); if ((f = fopen(fp, "wb"))) { fwrite(m, 1, n, f); fclose(f); nd++; }
            if (sp) { for (uint64_t o = 0; o < n; o += 0x1000) m[o >> 12] = (uint8_t)nvn_sparse_mapped(t->pool, (uint64_t)(uintptr_t)t->mem + o, 0x1000);
                snprintf(fp, sizeof fp, "%s/zbm_%llu.bin", dir, (unsigned long long)t->serial); if ((f = fopen(fp, "wb"))) { fwrite(m, 1, n >> 12, f); fclose(f); } }
            free(m); }
        MLOG("[zb] ser=%llu: block height log2 %d (packaged layout %#x), stride %u, depth %u, target %d, samples %d", (unsigned long long)t->serial, (int)t->L.tileH, t->d.pkg_layout, t->d.stride, t->d.depth, t->d.target, t->d.samples); }
}
// A packed 16-bit format that Metal has only with red and blue exchanged (RGB5, RGB5A1, RGB565: nvn_fmt_to_mtl's r/b swap): the bit position of red in Metal's format (blue is at bit 0); 4 for
// RGBA4, whose four nibbles Metal's ABGR4 holds in reverse (nvn_fmt_to_mtl's reversed mapping); else 0.
// Every host texture of these formats holds Metal's order, as Metal renders, clears and copies into it; only guest memory holds the guest's (red at bit 0). Bytes are converted where they cross:
// uploads (pkg_upload_), buffer ↔ texture copies (rb_swap_gpu), ReadTexels (rb_swap_rows) and stores into storage (gsb_store, rb_swap_gpu). Textures that read guest memory in place (linear and buffer textures, on a
// pool's buffer) take the swap when sampled instead (tex_by_id). Tears of the Kingdom's Depths: smeared rock with red and blue exchanged (GitHub issue #183); Super Mario RPG's RGBA4 shadowmask
// read its channels reversed and took the sunlight off Mushroom Way's battle ground
static uint64_t g_up_src_made;   // source buffers made (t_upload_src)
static id<MTLBuffer> up_big_src(uint64_t addr, uint64_t len, uint64_t *off, int may_split) {
    // Not once the raw memory table holds the whole pool (big_full): the lookup finds that buffer. Ocarina of Time's first scene made 4,664 of these in one batch, 2.1 GB counted against the working set for pages already wired
    os_unfair_lock_lock(&g_mu); int k = big_of(addr), in = k >= 0 && !g_big[k].full;
    if (k < 0 && len) { int i = pool_held(addr, len); in = i >= 0 && !g_pools[i].res && !pool_gmem_whole_locked(&g_pools[i]); }
    os_unfair_lock_unlock(&g_mu);
    if (!in || !len) return nil;
    uintptr_t pg = (uintptr_t)getpagesize(), a = (uintptr_t)addr & ~(pg - 1), b = ((uintptr_t)addr + len + pg - 1) & ~(pg - 1);
    // The staging budget does not count guest pages. End the batch only between textures so its completion can release those pages without invalidating a source already being assembled.
    size_t budget = up_src_budget();
    if (may_split && budget && g_up_src_bytes && b - a > budget - MIN(g_up_src_bytes, budget)) { up_flush(); up_begin(); }
    id<MTLBuffer> buf = [g_dev newBufferWithBytesNoCopy:(void *)a length:b - a options:MTLResourceStorageModeShared deallocator:nil];
    if (!buf) return nil;
    g_up_src_made++;
    if (budget) g_up_src_bytes += b - a;
    tmp_res_add(buf); [g_up_keep addObject:buf]; *off = (uint64_t)addr - a;
    return buf;
}
// A re-upload read every layer and level of a texture from guest memory when one page of it was written. Ocarina of Time fills a 1800x1380x8 RGBA8 array (38.5 MB) layer by layer
// from its CPU while it draws with it: 13 whole uploads in 6 frames, six of them in one frame, for 3 to 936 of its 2,466 pages each (docs/reference/frame-rate.md). A layer's level
// (a 3D texture's level) lies in a byte range of its own (nvn_tex.c), so the images to read are those with a page written since the stamp; pages are 16 KB, so an image that shares
// one with a written neighbour is read too. A byte each (level * layers + layer), *nup of them set; NULL when the layout does not say (read whole)
static int g_partial_upload_on = -1;
static uint8_t *pkg_written(const tex_t *t, const void *span, uint64_t since, const NvPkg *prev_pk, unsigned levels, unsigned layers, unsigned *nup) {
    if (g_partial_upload_on < 0) { const char *e = getenv("DM_NVN_PARTIAL_UPLOAD"); g_partial_upload_on = !e || atoi(e); }
    if (!g_partial_upload_on) return NULL;
    nvn_texlayout L; nvn_tex_layout(&t->d, &L);
    if (!span || !levels || levels > 16 || levels > t->d.levels || !L.layer_size || nvn_tex_data_size(&L) != nvn_tex_data_size(&t->L) || L.layer_size != t->L.layer_size || (uint64_t)layers * L.layer_size != nvn_tex_data_size(&L)) return NULL;
    // Demoted hot edge pages are not write-protected until pkg_upload_ calls nvn_dirty_protect above, so writes into them
    // may not have bumped nvn_dirty page generations. Include any changed demoted edge ranges here so partial upload agrees
    // with pkg_hot_edges_changed and catches concurrent hot-edge writes that landed before nvn_dirty_protect.
    uintptr_t hr[2][2]; int nhr = pkg_hot_dirty_ranges(prev_pk, t, hr);
    uint8_t *need = calloc((size_t)levels * layers, 1); if (!need) return NULL;
    uint64_t lo[17]; for (unsigned l = 0; l <= levels; l++) lo[l] = l < t->d.levels ? nvn_tex_level_offset(&t->d, l) : L.layer_size;
    *nup = 0;
    for (unsigned y = 0; y < layers; y++) {
        const uint8_t *m = (const uint8_t *)t->mem + (uint64_t)y * L.layer_size;
        uintptr_t ly_lo = (uintptr_t)m, ly_hi = ly_lo + L.layer_size;
        int ly_hot = 0;
        for (int k = 0; k < nhr && !ly_hot; k++) ly_hot = ly_lo < hr[k][1] && hr[k][0] < ly_hi;
        if (!ly_hot && !nvn_dirty_since_span(span, m, L.layer_size, since)) continue;
        for (unsigned l = 0; l < levels; l++) {
            int dirty = lo[l + 1] <= lo[l];
            if (!dirty && ly_hot) {
                uintptr_t im_lo = ly_lo + lo[l], im_hi = ly_lo + lo[l + 1];
                for (int k = 0; k < nhr && !dirty; k++) dirty = im_lo < hr[k][1] && hr[k][0] < im_hi;
            }
            if (!dirty) dirty = nvn_dirty_since_span(span, m + lo[l], lo[l + 1] - lo[l], since);
            if (dirty) { need[l * layers + y] = 1; ++*nup; }
        }
    }
    return need;
}
// CPU snapshots of whole textures and placement tiles share the same storage hazard check. GPU uploads express this dependency through queue order instead.
static int tex_cpu_wait(const tex_t *t) {
    uint64_t lo = (uint64_t)(uintptr_t)t->mem, hi = lo + t->L.size;
    // The existing write sets cover copies, updates and shader stores. Sparse mappings can alias another guest address, so a CPU upload cannot prove disjointness there.
    int pending = drw_valid() ? drw_hits(lo, t->L.size) || (nvn_sparse_gen() && g_ndrw) :
        pend_hits(lo, t->L.size) || g_sbw_over || sbw_hits(lo, hi) || gw_live(lo, hi) || (nvn_sparse_gen() && (g_npend || g_nsbw || g_sbw_w.n || g_fence > g_done));
    if (g_cb && (pending || b2b_texture_dep(t))) {
        if (!gpu_read_wait(WS_UPALLOC)) MDIE("CPU texture upload: the GPU did not finish its storage writes within 10 s");
        return 1;
    }
    if (!g_cb && (gw_live(lo, hi) || nvn_sparse_gen())) { mtl_finish_gpu_at(WS_UPALLOC); return 1; }
    return 0;
}
// A pitch-linear NVN descriptor can put the start of one row inside the previous row (Skyrim's 1280x720 RGBA8 texture uses 3840-byte strides).
// Keep the original row addresses when making a Metal-sized row. Only bytes inside the texture's storage have defined content here.
static id<MTLTexture> pkg_upload_(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse, MTLTextureUsage keep, id<MTLTexture> prev, const NvPkg *prev_pk, const void *span, uint64_t since, unsigned *taken) {
    MTLTextureDescriptor *d = tex_desc(t, 1);
    if (!d) return nil;
    d.usage |= keep & (MTLTextureUsageRenderTarget | MTLTextureUsagePixelFormatView);
    int rb_shift = rb_packed_shift(t->d.format);   // the RGB565 family is repacked into Metal's order on the CPU (rb_packed_shift)
    int rgb3 = rgb3_comp_bytes(t->d.format);       // 3-component formats are widened to 4 components on the CPU (rgb3_expand_rows)
    int linear = (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) != 0;   // linear storage no view could take (linear_fit): its rows are copied on the CPU
    int direct = !linear && !rb_shift && !rgb3 && stamp && g_nvn_deswz_gpu && !(t->pool && nvn_sparse_pool(t->pool)) && nvn_deswz_gpu_direct_supported(&t->d);
    if (direct) d.usage |= MTLTextureUsageShaderWrite | MTLTextureUsagePixelFormatView;
    id<MTLTexture> cand = reuse;
    if (!cand && stamp) {
        cand = pkg_pool_take(d);
        if (cand && atomic_load_explicit(&g_up_lost_n, memory_order_relaxed)) up_lost_take(cand);
    }
    id<MTLTexture> mt = cand && cand.pixelFormat == d.pixelFormat && cand.width == d.width && cand.height == d.height && cand.depth == d.depth && cand.arrayLength == d.arrayLength && cand.mipmapLevelCount == d.mipmapLevelCount && cand.textureType == d.textureType
                        && (cand.usage & d.usage) == d.usage
                        ? cand : [g_dev newTextureWithDescriptor:d];
    if (!mt) { RED_ONCE(2, "failed to create MTLTexture %ux%u format %#x target %d", t->d.width, t->d.height, t->d.format, t->d.target); return nil; }
    if (mt.allocatedSize >= (256u << 20)) { static int nb; if (nb++ < 20)   // the textures that take most of the GPU's memory (a GPU out-of-memory error says nothing of which)
        MLOG("large texture ser=%llu %ux%ux%u format %#x target %d levels %u: %llu MB%s", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels,
             (unsigned long long)(mt.allocatedSize >> 20), t->pool && nvn_sparse_pool(t->pool) ? ", in a sparse virtual pool" : t->pool && (t->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) ? ", in a virtual pool" : ""); }
    if (g_allocprof > 0) { static int n; if (n++ < 30 || n % 500 == 0) MLOG("new texture (%s) #%d ser=%llu %ux%ux%u format %#x target %d levels %u storage %p", __func__, n, (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels, (void *)t->mem); }
    res_add(mt);   // Both first upload and re-upload register residency here (Metal 4 does not make resources resident automatically; a missed registration = GPU address page fault)
    if (stamp) tex_meta_set(mt, t, TEX_META_PACKAGED, 0);
    int sparse = t->pool && nvn_sparse_pool(t->pool);
    g_up_sparse_untracked = 0;
    if (stamp) {   // no stamp: a one-time upload of content the CPU will not change (tex_init_fill), with no write tracking
        *stamp = nvn_dirty_now();
        if (sparse) g_up_sparse_untracked = !nvn_sparse_protect(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size); else nvn_dirty_protect(t->mem, t->L.size); }
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    size_t mbpb = rgb3 ? (size_t)rgb3 * 4u : (size_t)bpb;
    unsigned layers = (t->d.target == 4 || t->d.target == 9) ? t->d.depth : t->d.target == 8 ? 6 : t->d.target == 3 ? t->d.height : 1;   // a cube array's depth counts layer-faces (tex_desc)
    // Taken after the stamp and the protect: a write that lands from here on faults and is found at the next look
    uint8_t *need = NULL; unsigned nimg = (unsigned)d.mipmapLevelCount * layers, nup = 0;
    if (prev && prev != mt && stamp && !sparse && !linear && bpb && d.sampleCount <= 1 && prev.pixelFormat == mt.pixelFormat && prev.textureType == mt.textureType && prev.sampleCount == mt.sampleCount
        && prev.width == mt.width && prev.height == mt.height && prev.depth == mt.depth && prev.arrayLength == mt.arrayLength && prev.mipmapLevelCount == mt.mipmapLevelCount)
        need = pkg_written(t, span, since, prev_pk, (unsigned)d.mipmapLevelCount, layers, &nup);
    if (need && nup == nimg) { free(need); need = NULL; }
    if (need && taken) *taken = nimg - nup;
    size_t total = 0;
    for (unsigned l = 0; l < d.mipmapLevelCount; l++) {
        uint32_t w, h, z; tex_lsize(t, l, &w, &h, &z);
        unsigned n = layers; if (need) { n = 0; for (unsigned y = 0; y < layers; y++) n += need[l * layers + y]; }
        total += (size_t)((w + bw - 1) / bw) * mbpb * ((h + bh - 1) / bh) * z * n;
    }
    g_bp_up_bytes += total;
    void *mb; uint64_t mo;
    // A texture in a large pool (BIG_MIN) or one that holds only textures is read through a buffer of its own, held by the upload batch: a one-time read must not leave that memory wired for good
    id<MTLBuffer> upsrc = nil; unsigned src_batch = 0;   // the upload batch that holds upsrc (g_up_seq)
    if (!linear && !rb_shift && !rgb3 && !sparse && g_nvn_deswz_gpu) { up_begin(); upsrc = up_big_src((uint64_t)t->mem, t->L.size, &mo, 1); src_batch = g_up_seq; if (upsrc) mb = (__bridge void *)upsrc; }
    // Deswizzle a sparse pool's texture directly through its GPU page table. DM_NVN_ZBLOCK takes the CPU path to count blocks there.
    uint64_t *spt = NULL, spn = 0;
    t_tex_upload_lookup = 1;
    if (sparse && !linear && !rb_shift && !rgb3 && g_nvn_deswz_gpu && nvn_deswz_gpu_sparse_supported() && !((uintptr_t)t->mem & 15) && !(zblock_on() && t->d.format >= 0x79 && t->d.format <= 0x94)) {
        spn = sp_pages_n((uint64_t)(uintptr_t)t->mem, t->L.size);
        if (!(spt = malloc((size_t)spn * sizeof *spt))) MDIE("sparse page table of %llu pages", (unsigned long long)spn);
        up_begin(); src_batch = g_up_seq;
        if (!sp_pages_gpu(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size, spt, 0)) { free(spt); spt = NULL; }
    }
    int use_gpu = !linear && !rb_shift && !rgb3 && g_nvn_deswz_gpu && (sparse ? spt != NULL : upsrc || mtl_addr((uint64_t)t->mem, t->L.size, &mb, &mo));
    t_tex_upload_lookup = 0;
    if (g_nvn_deswz_gpu && !use_gpu && !sparse && !rb_shift && !rgb3 && !linear) RED_ONCE(40, "swizzled texture storage is not in a memory pool; falling back to the CPU");
    if (use_gpu) {
        // The GPU reads the memory pool at execution time, which is closer to a real Switch than a snapshot at CPU upload time; the dirty-page stamp is still taken before encoding, and later writes still trigger a re-upload.
        up_begin();
        if (direct && !need && !(mo & 7)) {
            id<MTLTexture> view = [mt newTextureViewWithPixelFormat:MTLPixelFormatRGBA16Uint textureType:MTLTextureType2DArray levels:NSMakeRange(0,mt.mipmapLevelCount) slices:NSMakeRange(0,mt.arrayLength)];
            if (view) {
                if (!g_up_views) g_up_views=[NSMutableArray array];[g_up_views addObject:view];
                int ok=1;
                for(unsigned l=0;l<d.mipmapLevelCount;l++) {
                    size_t poff;id<MTLBuffer> params=up_param_alloc(&poff);
                    if(nvn_deswz_gpu_direct_m4(g_up_ce,g_up_ct,params,poff,(__bridge id<MTLBuffer>)mb,mo,&t->d,l,view)){ok=0;break;}
                    g_up_dispatched = 1;
                    g_direct_dispatches++;
                }
                if(ok){fbd_written(mt);ds_cc_inv(mt);col_cc_inv(mt);[g_up_texs addObject:mt];g_direct_uploads++;if(!g_cb)up_flush();return mt;}
                // Any encoded writes must finish before fallback copies replace
                // them; both versions read the same source and write all texels.
                [g_up_ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            }
        }
        size_t stg_off, src_buf_off = 0;
        id<MTLBuffer> stg = up_alloc(total ? total : 16, &stg_off);
        if (spt) {   // up_alloc may have flushed the batch that holds the buffers the page table names: rebuild in this batch, then copy into the shared upload block (already resident, avoiding per-upload MTLBuffer + residency commit)
            if (g_up_seq != src_batch && !sp_pages_gpu(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size, spt, 0)) {
                free(spt); spt = NULL; mb = NULL;
            } else {
                size_t spt_bytes = (size_t)spn * sizeof *spt;
                id<MTLBuffer> table = up_shared_alloc(spt_bytes, &src_buf_off);
                memcpy((uint8_t *)table.contents + src_buf_off, spt, spt_bytes);
                mb = (__bridge void *)table;
                mo = (uint64_t)(uintptr_t)t->mem;
                free(spt); spt = NULL;
            }
        }
        // up_alloc may have flushed the batch that held the first source buffer: only then the new batch needs one of its own. Made for every texture, each staged upload from a large pool
        // put its storage twice into the residency set (Switch Sports Resort's first court frame: 855 textures, 1.8 GB of source buffers for 908 MB of storage; t_upload_src)
        if (upsrc && g_up_seq != src_batch) {
            upsrc = up_big_src((uint64_t)t->mem, t->L.size, &mo, 0);
            mb = (__bridge void *)upsrc;   // if the new buffer was refused, fall back to the CPU instead of using the old batch's address
        }
        size_t off = 0; int enc_ok = g_up_ce != nil && mb != NULL, nb0 = g_nup_blits;
        for (unsigned l = 0; enc_ok && l < d.mipmapLevelCount; l++) {
            uint32_t w, h, z; tex_lsize(t, l, &w, &h, &z);
            size_t pitch = (size_t)((w + bw - 1) / bw) * bpb, rows = (h + bh - 1) / bh, img = pitch * rows;
            for (unsigned y = 0; y < layers; ) {
                if (need && !need[l * layers + y]) { up_copy_add(prev, MTLSizeMake(w, h, z), mt, y, l); y++; continue; }
                unsigned run = 1;
                if (z == 1) while (y + run < layers && (!need || need[l * layers + y + run])) run++;
                size_t poff; id<MTLBuffer> params = up_param_alloc(&poff);   // Metal 4 has no setBytes: the parameter block of each deswizzle is cut from a shared block (no new GPU buffer each time)
                if (nvn_deswz_gpu_encode_layers_m4(g_up_ce, g_up_ct, params, poff, (__bridge id<MTLBuffer>)mb, src_buf_off, mo, sparse, &t->d, l, y, run, stg, stg_off + off, pitch, img)) { enc_ok = 0; break; }
                g_up_dispatched = 1;
                for (unsigned k = 0; k < run; k++) {
                    up_blit_add(stg, stg_off + off, pitch, img, MTLSizeMake(w, h, z), mt, y + k, l);
                    off += img * z;
                }
                y += run;
            }
        }
        if (enc_ok) {
            [g_up_texs addObject:mt];
            if (!g_cb) up_flush();
            free(need);
            return mt;
        }
        g_nup_blits = nb0;   // Roll back the copies already recorded for this texture: the already-encoded deswizzle only writes the staging area and is harmless; this texture takes the CPU path below instead
        if (!g_cb) up_flush();
        if (mb) RED_ONCE(41, "GPU deswizzle does not support format %#x target %d; falling back to the CPU", t->d.format, t->d.target);
        else RED_ONCE(196, "could not retain a texture source in the new upload batch; falling back to the CPU");
    }

    // A sparse pool's texture is read through a copy gathered from its page table, unmapped pages as 0 (a mip tail at a 4 KB offset has no host alias; reading the alias stopped the host with SIGBUS)
    // (after the GPU writes stored into that memory: sp_store_wait)
    g_up_cpu_count++;
    if (tex_cpu_wait(t) && stamp) {
        // CPU writes could have unprotected pages while we waited. Take a new stamp and protect again before snapshotting them.
        *stamp = nvn_dirty_now();
        if (sparse) g_up_sparse_untracked = !nvn_sparse_protect(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size); else nvn_dirty_protect(t->mem, t->L.size);
    }
    const uint8_t *src = t->mem; uint8_t *part = NULL;
    free(spt);
    if (sparse) {
        if (!(part = malloc(t->L.size ? t->L.size : 1))) MDIE("sparse texture copy of %llu bytes failed", (unsigned long long)t->L.size);
        sp_store_wait(t); nvn_sparse_copy(t->pool, part, (uint64_t)(uintptr_t)t->mem, t->L.size); src = part;
    }
    up_begin();
    id<MTLBuffer> stg = [g_dev newBufferWithLength:total ? total : 16 options:MTLResourceStorageModeShared];
    if (!stg) MDIE("staging buffer allocation of %zu bytes failed", total ? total : 16);
    res_add(stg); [g_up_keep addObject:stg];
    size_t off = 0;
    int zb = zblock_on() && t->d.format >= 0x79 && t->d.format <= 0x94; if (zb) { g_zb_ser = t->serial; g_zb_n = (int)MIN(d.mipmapLevelCount, 16u); memset(g_zb, 0, sizeof g_zb); memset(g_zb_tot, 0, sizeof g_zb_tot); }
    for (unsigned l = 0; l < d.mipmapLevelCount; l++) {
        uint32_t w, h, z; tex_lsize(t, l, &w, &h, &z);
        size_t pitch = (size_t)((w + bw - 1) / bw) * bpb, mpitch = (size_t)((w + bw - 1) / bw) * mbpb, rows = (h + bh - 1) / bh;
        for (unsigned y = 0; y < layers; y++) {
            if (need && !need[l * layers + y]) { up_copy_add(prev, MTLSizeMake(w, h, z), mt, y, l); continue; }
            if (linear) {   // one 2D level (linear_fit): rows of the storage's stride, the same pitch GetStorageSize counts
                size_t srow = tex_linear_row(t);
                if (l || y || z != 1 || !srow || rows > t->L.size / srow) { RED_ONCE(153, "linear texture upload: %ux%u format %#x target %d levels %u is not one 2D level of rows (stride %zu)", t->d.width, t->d.height, t->d.format, t->d.target, t->d.levels, srow); break; }
                for (size_t r = 0; r < rows; r++) linear_copy_row((uint8_t *)stg.contents + off + r * mpitch, src, t->L.size, r * srow, pitch);
            } else if (nvn_deswizzle(&t->d, l, y, src, (uint8_t *)stg.contents + off, mpitch)) { RED_ONCE(9, "deswizzle failed format %#x target %d", t->d.format, t->d.target); break; }
            if (rgb3) rgb3_expand_rows((uint8_t *)stg.contents + off, w, rows, z, mpitch, mpitch * rows, rgb3, rgb3_alpha_bits(t->d.format));
            if (rb_shift) rb_swap_rows((uint8_t *)stg.contents + off, pitch, rows, z, pitch, pitch * rows, rb_shift);
            if (zb && l < 16) { const uint64_t *q = (const uint64_t *)((const uint8_t *)stg.contents + off); size_t nb = mpitch * rows * z / 16;
                for (size_t i = 0; i < nb; i++) g_zb[l] += !(q[2 * i] | q[2 * i + 1]);
                g_zb_tot[l] += (uint32_t)nb; }
            up_blit_add(stg, off, mpitch, mpitch * rows, MTLSizeMake(w, h, z), mt, y, l);
            off += mpitch * rows * z;
        }
    }
    free(part); free(need);
    up_flush();
    return mt;
}
static uint64_t g_tex_zeroed;
// New render targets made while a pass opens (rp_begin_ex_) are zeroed by that pass's load clear instead of an upload-batch copy; a clear of the game's own makes the zeros unneeded.
// New GPU-only (CPU_NO_ACCESS) render targets made outside an open pass are zeroed in a clear pass on g_cb when no non-blit encoder is open, avoiding upload-batch copies and allocator waits.
// Single-sample Depth16Unorm / Depth32Float keep tex_zero_fill's row copies in tex_zero_main (clear passes on large depth attachments hit M3 Pro OutOfMemory; docs/reference/memory.md).
enum { ZP_MAX = 16 };
static int g_zp_open; static unsigned g_zp_n; static __unsafe_unretained id<MTLTexture> g_zp[ZP_MAX]; static uint8_t g_zp_gpu[ZP_MAX];
static uint64_t g_zp_cleared, g_zp_copied, g_zp_game, g_zm_main, g_zm_batch;
static int zp_eligible(id<MTLTexture> mt) {
    MTLTextureType tt = mt.textureType; MTLPixelFormat pf = mt.pixelFormat;
    if (!(mt.usage & MTLTextureUsageRenderTarget) || mt.mipmapLevelCount != 1 || mt.arrayLength != 1) return 0;
    if (tt != MTLTextureType2D && tt != MTLTextureType2DMultisample) return 0;
    if (pf == MTLPixelFormatA8Unorm || pf == MTLPixelFormatX32_Stencil8 || pf == MTLPixelFormatRGB9E5Float) return 0;
    if ((uint64_t)mt.width * mt.height >= (1ull << 24)) return 0;   // keep >= 16M-pixel targets off pass-clear folding so rpa_ok stays active
    return 1;
}
static int tex_gpu_only(const tex_t *t, id<MTLTexture> mt) {
    return t && t->pool && (t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) && (mt.usage & MTLTextureUsageRenderTarget) && mt.textureType != MTLTextureType3D;
}
static int tex_zero_main(id<MTLTexture> mt) {
    if (!g_cb || g_tf_enc || enc_open() || (g_cb_enc && g_cb_enc != g_blit)) return 0;
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) return 0;
    MTLPixelFormat pf = mt.pixelFormat; MTLTextureType tt = mt.textureType;
    int depth = pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float || pf == MTLPixelFormatDepth32Float_Stencil8;
    int stencil = pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatDepth32Float_Stencil8;
    int multisample = tt == MTLTextureType2DMultisample || tt == MTLTextureType2DMultisampleArray;
    if (tt == MTLTextureType3D || tt == MTLTextureTypeTextureBuffer) return 0;
    if (pf == MTLPixelFormatA8Unorm || pf == MTLPixelFormatX32_Stencil8 || pf == MTLPixelFormatRGB9E5Float) return 0;
    if (!multisample && (pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float)) return 0;
    if (g_b2b_n) b2b_flush();
    enc_close_blit();
    NSUInteger slices = mt.arrayLength * (tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray ? 6 : 1);
    for (NSUInteger l = 0; l < mt.mipmapLevelCount; l++) {
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        if (slices > 1) rp.renderTargetArrayLength = slices;
        if (!depth && !stencil) { MTLRenderPassColorAttachmentDescriptor *c = rp.colorAttachments[0]; c.texture = mt; c.level = l; c.slice = 0;
            c.loadAction = MTLLoadActionClear; c.storeAction = MTLStoreActionStore; c.clearColor = MTLClearColorMake(0, 0, 0, 0); }
        if (depth) { MTLRenderPassDepthAttachmentDescriptor *d = rp.depthAttachment; d.texture = mt; d.level = l; d.slice = 0;
            d.loadAction = MTLLoadActionClear; d.storeAction = MTLStoreActionStore; d.clearDepth = 0; }
        if (stencil) { MTLRenderPassStencilAttachmentDescriptor *st = rp.stencilAttachment; st.texture = mt; st.level = l; st.slice = 0;
            st.loadAction = MTLLoadActionClear; st.storeAction = MTLStoreActionStore; st.clearStencil = 0; }
        enc_r_end(enc_r_begin(rp));
    }
    tex_wf_note_id(mt);
    if (!g_zm_main++) MLOG("new render targets: zeroed on the main command buffer when no pass is open (first %lux%lu format %lu)", (unsigned long)mt.width, (unsigned long)mt.height, (unsigned long)pf);
    return 1;
}
static void tex_zero_fill_rt(const tex_t *t, id<MTLTexture> mt) {
    int gpu = tex_gpu_only(t, mt);
    if (g_zp_open && g_zp_n < ZP_MAX && zp_eligible(mt)) { g_zp_gpu[g_zp_n] = (uint8_t)gpu; g_zp[g_zp_n++] = mt; return; }
    if (gpu && tex_zero_main(mt)) return;
    g_zm_batch++; tex_zero_fill(mt);
}
static id<MTLTexture> zp_take(id<MTLTexture> a) {
    if (!a || !g_zp_n) return nil;
    id<MTLTexture> root = a.parentTexture ? a.parentTexture : a;
    for (unsigned i = 0; i < g_zp_n; i++) if (g_zp[i] == a || g_zp[i] == root) { id<MTLTexture> t = g_zp[i]; g_zp_n--; g_zp[i] = g_zp[g_zp_n]; g_zp_gpu[i] = g_zp_gpu[g_zp_n]; return t; }
    return nil;
}
static void zp_close(void) {
    g_zp_open = 0;
    while (g_zp_n) { g_zp_n--; id<MTLTexture> t = g_zp[g_zp_n]; g_zp_copied++; if (g_zp_gpu[g_zp_n] && tex_zero_main(t)) continue; g_zm_batch++; tex_zero_fill(t); }
}
static void tex_zero_fill(id<MTLTexture> mt) {
    static int warned;
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) return;   // the upload batch belongs to the submit thread only
    tex_wf_note_id(mt);
    MTLTextureType tt = mt.textureType;
    MTLPixelFormat pf = mt.pixelFormat;
    int depth = pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float || pf == MTLPixelFormatDepth32Float_Stencil8;
    int stencil = pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatDepth32Float_Stencil8;
    int multisample = tt == MTLTextureType2DMultisample || tt == MTLTextureType2DMultisampleArray;
    if (multisample && !depth && !stencil && !(mt.usage & MTLTextureUsageRenderTarget)) return;   // no render pass can clear it (tex_desc gives every multisample texture the usage)
    size_t dbpp = multisample ? 0 : pf == MTLPixelFormatDepth16Unorm ? 2 : pf == MTLPixelFormatDepth32Float ? 4 : 0;
    if (dbpp) {   // by copies, in pieces of rows: a row is at most 64 KB (16384 x 4), the zero buffer at least 4 MB, so it is never grown for a depth texture
        id<MTLBuffer> zb = zero_buf((size_t)mt.width * dbpp); if (!zb) return;
        NSUInteger slices = mt.arrayLength * (tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray ? 6 : 1);
        up_begin();
        for (NSUInteger l = 0; l < mt.mipmapLevelCount; l++) {
            NSUInteger w = MAX(mt.width >> l, 1u), h = MAX(mt.height >> l, 1u), step = MAX((NSUInteger)1, MIN(h, zb.length / (w * dbpp)));
            for (NSUInteger y = 0; y < slices; y++) for (NSUInteger y0 = 0; y0 < h; y0 += step) {
                NSUInteger n = MIN(step, h - y0);
                up_blit_add_at(zb, 0, w * dbpp, w * dbpp * n, MTLSizeMake(w, n, 1), mt, y, l, MTLOriginMake(0, y0, 0));
            }
        }
        [g_up_texs addObject:mt];
        if (!g_cb) up_flush();
        if (!g_tex_zeroed++) MLOG("new-texture zeroing: on (new Metal textures are undefined; new Switch memory reads 0)");
        return;
    }
    if (depth || stencil || multisample) {
        up_begin();
        if (g_up_ce) { m4_end_local(g_up_ce); g_up_ce = nil; g_up_dispatched = 0; }
        NSUInteger slices = mt.arrayLength * (tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray ? 6 : 1);
        for (NSUInteger l = 0; l < mt.mipmapLevelCount; l++) for (NSUInteger y = 0; y < slices; y++) {
            MTL4RenderPassDescriptor *pd = [MTL4RenderPassDescriptor new];
            if (!depth && !stencil) { pd.colorAttachments[0].texture = mt; pd.colorAttachments[0].level = l; pd.colorAttachments[0].slice = y;
                pd.colorAttachments[0].loadAction = MTLLoadActionClear; pd.colorAttachments[0].storeAction = MTLStoreActionStore; pd.colorAttachments[0].clearColor = MTLClearColorMake(0,0,0,0); }
            if (depth) { pd.depthAttachment.texture = mt; pd.depthAttachment.level = l; pd.depthAttachment.slice = y;
                pd.depthAttachment.loadAction = MTLLoadActionClear; pd.depthAttachment.storeAction = MTLStoreActionStore; pd.depthAttachment.clearDepth = 0; }
            if (stencil) { pd.stencilAttachment.texture = mt; pd.stencilAttachment.level = l; pd.stencilAttachment.slice = y;
                pd.stencilAttachment.loadAction = MTLLoadActionClear; pd.stencilAttachment.storeAction = MTLStoreActionStore; pd.stencilAttachment.clearStencil = 0; }
            id<MTL4RenderCommandEncoder> e = [g_up_cb renderCommandEncoderWithDescriptor:pd];
            [e barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()]; m4_end_local(e);
        }
        g_up_ce = [g_up_cb computeCommandEncoder];
        [g_up_ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()];
        [g_up_ce setArgumentTable:g_up_ct]; [g_up_texs addObject:mt];
        if (!g_cb) up_flush();
        if (multisample && !depth && !stencil) { static int ms; if (!ms++) MLOG("new-texture zeroing: multisample colour textures are cleared in a render pass (first %lux%lu format %lu, %lu samples)", (unsigned long)mt.width, (unsigned long)mt.height, (unsigned long)pf, (unsigned long)mt.sampleCount); }
        return;
    }
    if (tt == MTLTextureTypeTextureBuffer) return;
    size_t bpp = mtl_pf_bytes(mt.pixelFormat);
    if (!bpp) { if (!warned++) MLOG("new-texture zeroing: pixel format %lu not cleared (compressed / unsupported)", (unsigned long)mt.pixelFormat); return; }
    NSUInteger slices = mt.arrayLength * (tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray ? 6 : 1);
    size_t need = (size_t)mt.width * bpp * mt.height * mt.depth;   // level 0, one slice is the largest
    if (need > (64u << 20)) { static int big; if (!big++) MLOG("new-texture zeroing: %lux%lux%lu exceeds 64 MB, not cleared", (unsigned long)mt.width, (unsigned long)mt.height, (unsigned long)mt.depth); return; }
    // In pieces of rows, as depth above: a row is at most 256 KB (16384 x 16), so the zero buffer stays at its 4 MB. Copying a whole image grew it to the largest texture zeroed, and
    // it stayed resident at that size for good: Ocarina of Time's was 64 MB on the iPhone 17
    id<MTLBuffer> zb = zero_buf((size_t)mt.width * bpp); if (!zb) return;
    up_begin();
    for (NSUInteger l = 0; l < mt.mipmapLevelCount; l++) {
        NSUInteger w = MAX(mt.width >> l, 1u), h = MAX(mt.height >> l, 1u), z = tt == MTLTextureType3D ? MAX(mt.depth >> l, 1u) : 1;
        NSUInteger row = w * bpp, rows = MIN(h, zb.length / row);
        NSUInteger depth = MAX((NSUInteger)1, MIN(z, zb.length / (row * h)));   // copy whole depth slices together when they fit
        for (NSUInteger slice = 0; slice < slices; slice++) for (NSUInteger d = 0; d < z; d += depth) for (NSUInteger y = 0; y < h; y += rows) {
            NSUInteger n = MIN(rows, h - y);
            up_blit_add_at(zb, 0, row, row * n, MTLSizeMake(w, n, MIN(depth, z - d)), mt, slice, l, MTLOriginMake(0, y, d));
        }
    }
    [g_up_texs addObject:mt];
    if (!g_cb) up_flush();
    if (!g_tex_zeroed++) MLOG("new-texture zeroing: on (new Metal textures are undefined; new Switch memory reads 0)");
}

// Initial content: what a memory pool's storage holds at nvnMemoryPoolInitialize is the pool's content, also in a pool the CPU cannot access afterwards (CPU_NO_ACCESS), where the
// game never writes it again. Rhythm Heaven Groove reads each texture file into memory and makes a CPU_NO_ACCESS | GPU_CACHED pool on it (245 by its first screens), with BC7 textures
// that have no packaged layout; as GPU textures of zeros its sprite shader discarded every fragment (alpha 0) and the screen stayed black. A new texture in such a pool whose storage
// holds data is filled from it once, as a GPU texture that can still be rendered into (no re-upload on page writes, unlike packaged / CPU-written ones). Left out: storage of zeros
// (the zero fill does the same), COMPRESSIBLE textures (their memory is meaningless without the compression tags), multisample and depth / stencil. An ordinary texture in a
// sparse virtual pool can also start with data in the mapped pages, as DOOM Eternal's font atlas does. Read it through the page table, including mappings with no CPU alias.
// In a pool the CPU can write, the same holds for storage the game flushed (nvnMemoryPoolFlushMappedRange) before the texture's first use, when the GPU has not written it yet
// (nvn_flushed in hle_nvn.c: Breath of the Wild's sky scattering tables, copied into their pools and flushed; without them the sky was brownish grey).
// In a CPU_UNCACHED pool the CPU's writes reach memory with no flush, and the GPU reads that memory: what the storage holds at the texture's first use is its
// content there too, flushed or not. Donkey Kong Country: Tropical Freeze's title logo and menu panels (ASTC 5x5, no packaged layout) sit in CPU_UNCACHED | GPU_CACHED pools
// (flags 0x22) whose storage holds their texels at first use (the 912x512 logo: 242,374 of 376,832 bytes non-zero), never flushed; as GPU textures of zeros they were magenta
static int tex_init_fill(const tex_t *t, id<MTLTexture> mt) {
    if (!t->mem || !t->pool || t->has_layout) return 0;
    int sparse = nvn_sparse_pool(t->pool);
    if ((t->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) && (!sparse || (t->d.flags & NVN_TEXTURE_FLAGS_SPARSE))) return 0;
    if (t->d.samples > 1 || ((int)mt.pixelFormat >= 250 && (int)mt.pixelFormat <= 262)) return 0;   // 250..262: Depth16Unorm … X24_Stencil8 (some names are macOS-only)
    int no_cpu = (t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) != 0, uncached = (t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED) != 0;
    // COMPRESSIBLE is a memory-compression hint, not a data format. In a CPU_NO_ACCESS pool the game never writes the storage, so the memory may mean nothing to the CPU (Rhythm Heaven Groove's render
    // targets). In a pool the CPU writes the texels are plain: SD GUNDAM G GENERATION CROSS RAYS (SDK 9.4.1) sets it on every texture it creates in 0xa2 pools and writes ordinary texels into them,
    // and skipping the fill left all 74 of them with content 0, the screen black but for text
    if (no_cpu && (t->d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE)) return 0;
    if (!no_cpu && !uncached && !nvn_flushed(t->mem, t->L.size)) return 0;
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) return 0;   // the upload batch belongs to the submit thread
    mtl_gpu_write_wait_tex(t);
    uint8_t *mapped = NULL;
    if (sparse) {
        mapped = malloc(t->L.size);
        if (!mapped) MDIE("initial content: sparse texture copy of %llu bytes failed", (unsigned long long)t->L.size);
        nvn_sparse_copy(t->pool, mapped, (uint64_t)(uintptr_t)t->mem, t->L.size);
    }
    const uint8_t *storage = mapped ? mapped : t->mem;
    static int stale_keep = -1; if (stale_keep < 0) { const char *e = getenv("DM_NVN_STALE_FLOAT"); stale_keep = e && atoi(e) == 1; }
    int any = mem_any(storage, t->L.size);
    int nonfinite = any && no_cpu && !stale_keep && storage_has_nonfinite(t, mt, storage);
    free(mapped);
    if (!any) return 0;
    if (nonfinite) {
        static uint64_t ns;
        if (ns++ < 8 || !(ns & (ns - 1))) MLOG("initial content: ser=%llu %ux%ux%u format %#x: its storage holds non-finite float texels; starts from zeros (%llu so far; DM_NVN_STALE_FLOAT=1 keeps it)",
                                               (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, (unsigned long long)ns);
        return 0;
    }
    if (pkg_upload(t, NULL, mt, 0, nil, NULL, 0, NULL) != mt) return 0;
    tex_wf_note_tex(mt);
    int why = no_cpu ? 0 : uncached ? 1 : 2;
    static uint64_t n[3]; if (n[why]++ < 4) MLOG("initial content: ser=%llu %ux%ux%u format %#x filled from its storage, %s (%llu so far)", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format,
                                                 (const char *[]){"a CPU_NO_ACCESS pool's", "a CPU_UNCACHED pool's", "flushed by the CPU before its first use"}[why], (unsigned long long)n[why]);
    return 1;
}

static int clear_rect_zero(int i);
// Whether a linear texture can be a view on its pool's buffer: 1 yes (*pf, *mb, *mo, *row filled), 0 not a linear texture this applies to, -1 its offset or pitch cannot make a Metal view.
// Metal requires non-overlapping rows and device-specific alignment (DM_TBUF_ALIGN can reproduce a phone's). If storage holds the content (linear_storage_ok), upload from it instead.
static NSUInteger tbuf_align(NSUInteger al);
// The offset a buffer texture's view may start at a multiple of, for its format: Metal's texture-buffer alignment or its linear-texture one, whichever is larger (16 bytes on an M4 Pro)
static NSUInteger tbuf_view_align(MTLPixelFormat pf) {
    NSUInteger a = [g_dev minimumTextureBufferAlignmentForPixelFormat:pf], l = [g_dev minimumLinearTextureAlignmentForPixelFormat:pf];
    return tbuf_align(a > l ? a : l);
}
static uint32_t tbuf_lead(int tid, id<MTLTexture> t);
static int linear_fit(const tex_t *t, uint32_t *pf, void **mb, uint64_t *mo, size_t *row) {
    // LINEAR_RENDER_TARGET is a linear layout too (SMBW's sky colour ramps: four 64×1 RGBA16F, written by the CPU every frame). Also in a pool the CPU cannot access, whose buffer holds what
    //   its storage held at creation (see tex_init_fill): Rhythm Heaven Groove's 228 linear R8 textures (sprite masks), read from files into CPU_NO_ACCESS pools, were private textures of zeros
    if (!(t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) || !t->mem || !t->pool) return 0;
    if (t->d.target != NVN_TEXTURE_TARGET_2D || t->d.levels > 1 || t->d.samples > 1) return 0;
    // The fallback through tex_desc logs the same diagnostic as for an oversized private texture.
    if (tex_2d_size_exceeds_limit(t)) return 0;
    uint8_t swz[4]; int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    if (!nvn_fmt_to_mtl(t->d.format, pf, swz) || !*pf || !bpb || bw != 1 || bh != 1) return 0;
    *row = tex_linear_row(t);
    if (!mtl_addr((uint64_t)t->mem, (uint64_t)*row * (t->d.height ? t->d.height : 1), mb, mo)) {
        if (t->pool && nvn_sparse_pool(t->pool)) return -2;   // unmapped sparse run: wait for a mapping rather than falling back to a standalone private texture
        RED_ONCE(64, "linear texture storage is not in a memory pool (%ux%u format %#x)", t->d.width, t->d.height, t->d.format); return 0;
    }
    if (rgb3_comp_bytes(t->d.format)) return -1;
    if (*row < (size_t)MAX(t->d.width, 1u) * bpb) return -1;
    NSUInteger al = tbuf_align([g_dev minimumLinearTextureAlignmentForPixelFormat:(MTLPixelFormat)*pf]);
    if (*mo % al || *row % al) {
        static int n; if (n++ < 4) MLOG("linear texture ser=%llu %ux%u format %#x flags %#x: offset %#llx / row pitch %zu not aligned to %lu bytes (%d so far)",
                                        (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format, t->d.flags, (unsigned long long)*mo, *row, (unsigned long)al, n);
        return -1;
    }
    return 1;
}
// Whether a linear texture's storage holds its content, so that one no view can take is uploaded from there and again after each CPU write (tex_mtl_), and read there (mtl_read_texels).
// In NVN a linear texture's content is its storage until the GPU writes it. LINEAR alone: always, as a GPU copy into it is written into the storage too (tex_storage_dst).
// LINEAR_RENDER_TARGET or IMAGE only say that the GPU may render or store into it, not that it does: Hades II decodes its Bink movies on the CPU into IMAGE | LINEAR R8 planes of
// 736-byte rows that its shaders only sample (GitHub issue #1956). Such a texture's storage holds its content while the GPU has not written it (gws_owned, from the GPU writes the
// commands record, mtl_tex_gpu_written), and one taken from it becomes a GPU texture at the GPU's next write there (cpu_unc_take / cpu_unc_drop). In a pool the CPU cannot write,
// GPU writes are not recorded: there it stays a GPU texture (its first fill takes its storage, tex_init_fill)
// Linear textures (LINEAR) in a CPU-visible pool: the game writes the pool memory directly from the CPU (SMBW's glyph cache: 2048×8192 R8, IMAGE|LINEAR, pool CPU_UNCACHED|GPU_CACHED,
// the font engine rasterizes glyphs into it on the CPU). A GPU-private texture never sees those writes → all menu / dialog text is blank. On unified memory, create a linear texture directly on the pool buffer (zero copy): the GPU reads the current content at execution time, same as NVN.
static id<MTLTexture> tex_linear(const tex_t *t, int *unmapped) {
    uint32_t pf = 0; void *mb; uint64_t mo; size_t row;
    int fit = linear_fit(t, &pf, &mb, &mo, &row);
    if (fit == -2) { if (unmapped) *unmapped = 1; return nil; }
    if (fit == -1) RED_ONCE(65, "linear texture %ux%u format %#x flags %#x: rows of %zu bytes no view can take, a private texture the CPU's writes do not reach (the GPU wrote its storage, or first used off the submit thread)",
                            t->d.width, t->d.height, t->d.format, t->d.flags, row);
    if (fit != 1) return nil;
    id<MTLBuffer> b = (__bridge id<MTLBuffer>)mb;
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:(MTLPixelFormat)pf width:t->d.width ? t->d.width : 1 height:t->d.height ? t->d.height : 1 mipmapped:NO];
    d.resourceOptions = b.resourceOptions;
    d.usage = MTLTextureUsageShaderRead | img_usage(t, (MTLPixelFormat)pf) | (t->d.flags & NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET ? MTLTextureUsageRenderTarget : 0);
    return [b newTextureWithDescriptor:d offset:mo bytesPerRow:row];
}
// in_storage (may be NULL): set when, off the submit thread, the texture's content is its storage and making the host texture would take an upload, or would make one the CPU's
// content never reaches; nil is returned then and the caller reads the storage (mtl_read_texels)
static void *tex_mtl_resolve(const tex_t *ct, int *in_storage, int retired, id<MTLTexture> __strong *owned);
// Present and ReadTexels can outlast a replay fence. Take a strong reference inside the resolver, before its local owners go away.
static id<MTLTexture> tex_mtl_(const tex_t *ct, int *in_storage) {
    id<MTLTexture> owned = nil;
    tex_mtl_resolve(ct, in_storage, 0, &owned);
    return owned;
}
static int bcp_up_fill(const tex_t *t, id<MTLTexture> mt); static void bcp_up_follow(const tex_t *t, id<MTLTexture> mt); static int bcp_find(const tex_t *t, tex_t *o);   // compressed-alias pairs: a side made, a side uploaded from storage
static id<MTLTexture> tex_mtl(const tex_t *ct) { AP_B; id<MTLTexture> r = tex_mtl_(ct, NULL); AP_E(4); return r; }
// An open replay can borrow until its submission fence. A serial or package holds the result, and retirement waits for that fence (nvn_owner.h).
static void *tex_mtl_replay_ref(const tex_t *ct) { AP_B; void *r = tex_mtl_resolve(ct, NULL, 0, NULL); AP_E(4); return r; }
#define tex_mtl_replay(ct) ((__bridge id<MTLTexture>)tex_mtl_replay_ref(ct))
enum { TEXINFO_MAX = 8 };
static os_unfair_lock g_texinfo_lk = OS_UNFAIR_LOCK_INIT;
static uint64_t g_texinfo_ser[TEXINFO_MAX]; static int g_texinfo_n;
// NVN storage is bytes, not descriptions: texture objects over one pool offset read and write one another's texels. A 4-sample colour target of W x H and the single-sample image
// of 2W x 2H in its format over the same offset are one storage, sample s of pixel (x, y) being texel (2x + (s & 1), 2y + (s >> 1)), and an engine may draw through one and read
// through the other: Metro 2033 Redux draws its effects (particles, beams, decals, the laser sight, the muzzle flash) into a 640x360 4-sample RGBA8_SRGB target over the bytes of
// its 1280x720 scene target, which its upscale reads (0x3c0000 bytes each). As two Metal allocations the effects went where nothing read them. Metal lays the two out alike: on
// Apple GPUs a 4-sample W x H texture placed over a 2W x 2H one in a heap holds every sample at that texel, compressed or not, in every colour format and size tried, when both
// have the same compression; 2 and 8 samples do not, nor a compressed one over an uncompressed one (Metal sizes those apart), checked by t_storage_pair. So whichever of a pair is
// made second is placed at offset 0 of the live other's heap (a resolution family's, image_texture, or recycled memory, rh_place) with its compression, only when Metal gives
// both one size and this GPU was seen to lay that kind of pair out so (pair_layout_ok, once per kind: GPUs no test ran on, the iPhone's among them, are checked as they run).
// It holds that heap's owner, so the heap waits for its next texture (rh_wait) only once both are gone, and it is not filled: the storage holds the other's content. While it
// lives, barriers flush aliased memory (resource_vis). A partner outside a heap (DM_NVN_RT_RECYCLE=0) keeps them apart with a red line.
@interface NvStoragePair : NSObject @end   // held by the second texture of a pair
@implementation NvStoragePair
- (void)dealloc { atomic_fetch_sub(&g_pair_n, 1); }
@end
static char g_pair_key;
static _Atomic unsigned g_pair_probes;
static size_t mtl_pf_block_bytes(MTLPixelFormat pf);
static int pair_layout_ok(MTLTextureDescriptor *a, MTLTextureDescriptor *b, uint32_t *bad) {
    typedef struct { NSUInteger pf, w, h; uint8_t c1, c4, ok; uint32_t bad; } kind;
    static os_unfair_lock lk = OS_UNFAIR_LOCK_INIT; static kind seen[32]; static unsigned n;
    MTLTextureDescriptor *one = a.sampleCount > 1 ? b : a, *four = a.sampleCount > 1 ? a : b;
    kind k = {one.pixelFormat, one.width, one.height, (uint8_t)(one.allowGPUOptimizedContents && !(one.usage & MTLTextureUsagePixelFormatView)),
              (uint8_t)(four.allowGPUOptimizedContents && !(four.usage & MTLTextureUsagePixelFormatView)), 0, UINT32_MAX};
    os_unfair_lock_lock(&lk);
    for (unsigned i = 0; i < n; i++) if (seen[i].pf == k.pf && seen[i].w == k.w && seen[i].h == k.h && seen[i].c1 == k.c1 && seen[i].c4 == k.c4) { *bad = seen[i].bad; os_unfair_lock_unlock(&lk); return seen[i].ok; }
    os_unfair_lock_unlock(&lk);
    static id<MTLComputePipelineState> ps[3]; static dispatch_once_t once;
    dispatch_once(&once, ^{ NSError *e = nil; id<MTLLibrary> lib = host_lib("pair", &e); const char *fn[3] = {"pair_cmp_f", "pair_cmp_u", "pair_cmp_i"};
        for (int i = 0; i < 3 && lib; i++) { id<MTLFunction> f = [lib newFunctionWithName:@(fn[i])]; ps[i] = f ? dev_cps(f, &e) : nil; } });
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    size_t bpt = mtl_pf_block_bytes(one.pixelFormat), row = one.width * bpt, bytes = row * one.height;
    id<MTLComputePipelineState> cmp = ps[pf_int_kind(one.pixelFormat)];
    MTLSizeAndAlign s1 = [g_dev heapTextureSizeAndAlignWithDescriptor:one], s4 = [g_dev heapTextureSizeAndAlignWithDescriptor:four];
    MTLHeapDescriptor *hd = [MTLHeapDescriptor new]; hd.type = MTLHeapTypePlacement; hd.storageMode = MTLStorageModePrivate; hd.size = MAX(s1.size, s4.size);
    id<MTLHeap> heap = cmp && bpt && hd.size ? [g_dev newHeapWithDescriptor:hd] : nil;
    id<MTLTexture> t1 = [heap newTextureWithDescriptor:one offset:0], t4 = [heap newTextureWithDescriptor:four offset:0];
    id<MTLBuffer> pat = t1 && t4 ? [g_dev newBufferWithLength:bytes options:MTLResourceStorageModeShared] : nil, cnt = [g_dev newBufferWithLength:4 options:MTLResourceStorageModeShared];
    if (pat && cnt) {
        uint32_t *q = pat.contents;   // every word its own value, each byte below 0x40 so no float format reads an infinity or a NaN
        for (size_t i = 0; i < bytes / 4; i++) q[i] = ((uint32_t)i * 2654435761u >> 2 & 0x3f3f3f3fu) | 1u;
        *(uint32_t *)cnt.contents = 0;
        id<MTLCommandBuffer> cb = cl_cb(); id<MTLBlitCommandEncoder> be = [cb blitCommandEncoder];   // two command buffers: the placement heap's textures are not tracked
        [be copyFromBuffer:pat sourceOffset:0 sourceBytesPerRow:row sourceBytesPerImage:bytes sourceSize:MTLSizeMake(one.width, one.height, 1) toTexture:t1 destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
        [be endEncoding]; [cb commit]; [cb waitUntilCompleted];
        id<MTLCommandBuffer> cc = cl_cb(); id<MTLComputeCommandEncoder> ce = [cc computeCommandEncoder];
        [ce useResource:t1 usage:MTLResourceUsageRead]; [ce useResource:t4 usage:MTLResourceUsageRead];
        [ce setComputePipelineState:cmp]; [ce setTexture:t1 atIndex:0]; [ce setTexture:t4 atIndex:1]; [ce setBuffer:cnt offset:0 atIndex:0];
        [ce dispatchThreads:MTLSizeMake(four.width, four.height, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)]; [ce endEncoding]; [cc commit]; [cc waitUntilCompleted];
        if (cb.status == MTLCommandBufferStatusCompleted && cc.status == MTLCommandBufferStatusCompleted) { k.bad = *(uint32_t *)cnt.contents; k.ok = !k.bad; }
    }
    atomic_fetch_add(&g_pair_probes, 1);
    MLOG("storage pair layout: %lux%lu format %lu (compression %d / %d) over its 4-sample half: %s (checked in %.2f ms)", (unsigned long)k.w, (unsigned long)k.h, (unsigned long)k.pf, k.c1, k.c4,
         k.ok ? "every sample at its NVN texel" : k.bad == UINT32_MAX ? "not checked (no scratch heap or no kernel)" : "samples elsewhere", (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1e6);
    os_unfair_lock_lock(&lk); if (n < 32) seen[n++] = k; os_unfair_lock_unlock(&lk);
    *bad = k.bad; return k.ok;
}
static id<MTLTexture> pair_texture(const tex_t *t, MTLTextureDescriptor *d0) {
    if (!pair_shape(t)) return nil;
    __block id<MTLTexture> other = nil;
    os_unfair_lock_lock(&g_smu);
    own_alias_at_locked(t->pool, t->off, ^(const alias_key *k, id shared) {   // the shared textures that start at this offset
        if (!other && pair_of(&t->d, &k->d) && [shared conformsToProtocol:@protocol(MTLTexture)]) other = shared;
    });
    os_unfair_lock_unlock(&g_smu);
    if (!other) return nil;
    char *key = &g_image_heap_owner_key; id owner = objc_getAssociatedObject(other, key);
    if (!owner) { key = &g_rh_owner_key; owner = objc_getAssociatedObject(other, key); }
    id<MTLHeap> heap = owner ? other.heap : nil;
    const char *why = !heap || other.heapOffset ? "is not at the start of a heap of the host's" : NULL;
    MTLTextureDescriptor *d = [d0 copy];
    d.allowGPUOptimizedContents = other.allowGPUOptimizedContents; d.usage |= other.usage & MTLTextureUsagePixelFormatView;   // (the format-view usage turns compression off)
    MTLSizeAndAlign need = {0};
    if (!why) {
        MTLTextureDescriptor *od = [MTLTextureDescriptor new];   // the size Metal gives the other: equal only with the same layout and compression
        od.textureType = other.textureType; od.pixelFormat = other.pixelFormat; od.width = other.width; od.height = other.height; od.sampleCount = other.sampleCount;
        od.storageMode = other.storageMode; od.usage = other.usage; od.allowGPUOptimizedContents = other.allowGPUOptimizedContents;
        need = [g_dev heapTextureSizeAndAlignWithDescriptor:d];
        uint32_t bad = 0;
        if (!need.size || need.size != [g_dev heapTextureSizeAndAlignWithDescriptor:od].size || need.size > heap.size) why = "takes another number of bytes in Metal";
        else if (!pair_layout_ok(d, od, &bad)) why = bad == UINT32_MAX ? "could not be checked against it on this GPU" : "this GPU lays out otherwise (its samples are not at NVN's texels)";
    }
    if (why) {
        RED_ONCE(174, "storage pair: ser=%llu %ux%u %d-sample format %#x shares its pool bytes with a %ux%u %d-sample texture that %s; kept apart, so what is drawn through one is not seen through the other",
                 (unsigned long long)t->serial, t->d.width, t->d.height, t->d.samples, t->d.format, (unsigned)other.width, (unsigned)other.height, (int)other.sampleCount, why);
        return nil;
    }
    id<MTLTexture> mt = [heap newTextureWithDescriptor:d offset:0]; if (!mt) return nil;
    objc_setAssociatedObject(mt, key, owner, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    if (key == &g_rh_owner_key) {
        atomic_store_explicit(&((NvRecycledHeap *)owner)->aliased, 1, memory_order_release);
        atomic_store_explicit(&g_ad_ext_dirty, 1, memory_order_release);
    }
    atomic_fetch_add(&g_pair_n, 1); objc_setAssociatedObject(mt, &g_pair_key, [NvStoragePair new], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    res_add(mt);
    static int n; if (n++ < 6) MLOG("storage pair: ser=%llu %ux%u %d-sample format %#x is placed over the %lux%lu %lu-sample texture at its pool bytes (%llu MB, compression %d)", (unsigned long long)t->serial,
                                    t->d.width, t->d.height, t->d.samples, t->d.format, (unsigned long)other.width, (unsigned long)other.height, (unsigned long)other.sampleCount,
                                    (unsigned long long)(heap.size >> 20), (int)d.allowGPUOptimizedContents);
    return mt;
}
// Clear a compressed resolution-family texture to zero in command order before a partial write or a cross-size copy destination, so every tile holds valid compressed zero blocks for its geometry
static void fam_clear_whole(id<MTLTexture> t0) {
    id<MTLTexture> base = t0; if (!base) return;
    while (base.parentTexture) base = base.parentTexture;
    uint64_t wh = 0; NvImageHeap *o = fam_owner(base, &wh);
    rp_end();
    if (base.usage & MTLTextureUsageRenderTarget) {
        enc_close_blit();
        MTLPixelFormat pf = base.pixelFormat;
        int depth = pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float || pf == MTLPixelFormatDepth32Float_Stencil8;
        int stencil = pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatDepth32Float_Stencil8;
        for (NSUInteger l = 0; l < base.mipmapLevelCount; l++) {
            MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
            if (!depth && !stencil) {
                rp.colorAttachments[0].texture = base; rp.colorAttachments[0].level = l; rp.colorAttachments[0].loadAction = MTLLoadActionClear;
                rp.colorAttachments[0].storeAction = MTLStoreActionStore; rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
            }
            if (depth) {
                rp.depthAttachment.texture = base; rp.depthAttachment.level = l; rp.depthAttachment.loadAction = MTLLoadActionClear;
                rp.depthAttachment.storeAction = MTLStoreActionStore; rp.depthAttachment.clearDepth = 0;
            }
            if (stencil) {
                rp.stencilAttachment.texture = base; rp.stencilAttachment.level = l; rp.stencilAttachment.loadAction = MTLLoadActionClear;
                rp.stencilAttachment.storeAction = MTLStoreActionStore; rp.stencilAttachment.clearStencil = 0;
            }
            enc_r_end(enc_r_begin(rp));
        }
        tex_wf_note_tex(base);
    } else {
        size_t bpp = mtl_pf_bytes(base.pixelFormat);
        size_t row0 = (size_t)base.width * bpp;
        id<MTLBuffer> zb = bpp ? zero_buf(row0) : nil;
        if (zb) {
            for (NSUInteger l = 0; l < base.mipmapLevelCount; l++) {
                NSUInteger w = MAX(base.width >> l, 1u), h = MAX(base.height >> l, 1u);
                size_t row = (size_t)w * bpp;
                NSUInteger step = MAX((NSUInteger)1, MIN(h, (NSUInteger)(zb.length / row)));
                for (NSUInteger y = 0; y < h; y += step) {
                    NSUInteger n = MIN(step, h - y);
                    enc_b_copy_buffer_texture(blit(), zb, 0, row, row * n, MTLSizeMake(w, n, 1), base, 0, l, MTLOriginMake(0, y, 0));
                }
            }
        }
    }
    if (o) fam_set_valid(o, wh);
}
static void fam_prepare_write(id<MTLTexture> t, int full) {
    uint64_t wh = 0; NvImageHeap *o = fam_owner(t, &wh);
    if (!o || !o->compressed || atomic_load_explicit(&o->valid_wh, memory_order_acquire) == wh) return;
    if (full) fam_set_valid(o, wh);
    else fam_clear_whole(t);
}
// A resolution family exposed through a writable bindless image pool (NVN_RB_IMGP) lets the GPU select which resolution sibling to write at runtime.
// The CPU cannot know that sibling ahead of dispatch to clear/transition Metal's lossless compression blocks or update valid_wh, so migrate the family
// once to an uncompressed heap while preserving the currently valid sibling's pixels. All other resolution families keep lossless compression.
// Also used to add usage (such as MTLTextureUsageShaderWrite) to every single-sample sibling while keeping offset-0 heap aliasing intact.
static id<MTLTexture> fam_decompress(const tex_t *t, id<MTLTexture> base0, MTLTextureUsage add_usage) {
    if (!t || !t->pool || !base0) return nil;
    id<MTLTexture> base = base0;
    while (base.parentTexture) base = base.parentTexture;
    NvImageHeap *o = fam_owner(base, NULL);
    if (!o) return nil;
    MTLTextureUsage check_usage = add_usage & ~MTLTextureUsageShaderAtomic;
    int need_atomic = (add_usage & MTLTextureUsageShaderAtomic) && !tex_atomic_capable(base);
    if (!o->compressed && (!check_usage || (base.usage & check_usage) == check_usage) && !need_atomic) return base;
    rp_end();
    NSMutableArray<id<MTLTexture>> *old_list = [NSMutableArray new];
    __block MTLTextureDescriptor *largest = nil;
    __block NSUInteger capacity = 0;
    os_unfair_lock_lock(&g_smu);
    own_alias_at_locked(t->pool, t->off, ^(const alias_key *k, id shared) {
        (void)k;
        if (![shared conformsToProtocol:@protocol(MTLTexture)]) return;
        id<MTLTexture> mt = shared;
        if (objc_getAssociatedObject(mt, &g_image_heap_owner_key) != o) return;
        if ([old_list indexOfObjectIdenticalTo:mt] != NSNotFound) return;
        [old_list addObject:mt];
        MTLTextureDescriptor *d = [MTLTextureDescriptor new];
        d.textureType = mt.textureType; d.pixelFormat = mt.pixelFormat; d.width = mt.width; d.height = mt.height; d.depth = mt.depth;
        d.arrayLength = mt.arrayLength; d.mipmapLevelCount = mt.mipmapLevelCount; d.sampleCount = mt.sampleCount;
        d.storageMode = mt.storageMode; d.cpuCacheMode = mt.cpuCacheMode; d.hazardTrackingMode = mt.hazardTrackingMode;
        d.resourceOptions = mt.resourceOptions;
        MTLTextureUsage uadd = mt.sampleCount <= 1 ? add_usage : 0;
        d.usage = mt.usage | uadd | (tex_atomic_capable(mt) || ((uadd & MTLTextureUsageShaderWrite) && pf_atomic(mt.pixelFormat)) ? MTLTextureUsageShaderAtomic : 0);
        d.allowGPUOptimizedContents = NO;
        MTLSizeAndAlign sz = [g_dev heapTextureSizeAndAlignWithDescriptor:d];
        if (sz.size > capacity) { capacity = sz.size; largest = d; }
    });
    { image_desc_loc lk = {(uint64_t)(uintptr_t)t->pool, t->off};
      for (const image_desc_ent *e = nvn_hm_get(&g_image_desc_loc, &lk); e; e = e->loc_next) {
          const tex_t *other = &e->t;
          if (other->d.format != t->d.format) continue;
          MTLTextureDescriptor *od = tex_desc(other, 0); if (!od) continue;
          if (other->d.samples <= 1) od.usage |= add_usage | (((add_usage & MTLTextureUsageShaderWrite) && pf_atomic(od.pixelFormat)) ? MTLTextureUsageShaderAtomic : 0);
          od.allowGPUOptimizedContents = NO;
          MTLSizeAndAlign sz = [g_dev heapTextureSizeAndAlignWithDescriptor:od];
          if (sz.size > capacity) { capacity = sz.size; largest = od; }
      } }
    os_unfair_lock_unlock(&g_smu);
    if (!old_list.count || !capacity || !largest) return nil;
    int reused;
    id<MTLHeap> heap = rh_heap(capacity, base.storageMode, base.cpuCacheMode, base.hazardTrackingMode, &reused);
    if (!heap) return nil;
    NvImageHeap *no = [NvImageHeap new]; no->heap = heap; no->compressed = 0; atomic_store_explicit(&no->valid_wh, 0, memory_order_relaxed);
    atomic_fetch_add(&g_image_heap_n, 1);
    id<MTLTexture> zero = [no->heap newTextureWithDescriptor:largest offset:0];
    if (zero) {
        objc_setAssociatedObject(zero, &g_image_heap_owner_key, no, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        tex_zero_fill(zero);
    }
    NSMutableArray<id<MTLTexture>> *new_list = [NSMutableArray arrayWithCapacity:old_list.count];
    id<MTLTexture> migrated = nil;
    for (id<MTLTexture> old_mt in old_list) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor new];
        d.textureType = old_mt.textureType; d.pixelFormat = old_mt.pixelFormat; d.width = old_mt.width; d.height = old_mt.height; d.depth = old_mt.depth;
        d.arrayLength = old_mt.arrayLength; d.mipmapLevelCount = old_mt.mipmapLevelCount; d.sampleCount = old_mt.sampleCount;
        d.storageMode = old_mt.storageMode; d.cpuCacheMode = old_mt.cpuCacheMode; d.hazardTrackingMode = old_mt.hazardTrackingMode;
        d.resourceOptions = old_mt.resourceOptions;
        MTLTextureUsage uadd = old_mt.sampleCount <= 1 ? add_usage : 0;
        d.usage = old_mt.usage | uadd | (tex_atomic_capable(old_mt) || ((uadd & MTLTextureUsageShaderWrite) && pf_atomic(old_mt.pixelFormat)) ? MTLTextureUsageShaderAtomic : 0);
        d.allowGPUOptimizedContents = NO;
        id<MTLTexture> new_mt = [no->heap newTextureWithDescriptor:d offset:0];
        if (!new_mt) return nil;
        objc_setAssociatedObject(new_mt, &g_image_heap_owner_key, no, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        id meta = objc_getAssociatedObject(old_mt, &g_tex_meta_key);
        if (meta) objc_setAssociatedObject(new_mt, &g_tex_meta_key, meta, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        id pair = objc_getAssociatedObject(old_mt, &g_pair_key);
        if (pair) objc_setAssociatedObject(new_mt, &g_pair_key, pair, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        res_add(new_mt);
        [new_list addObject:new_mt];
        if (old_mt == base) migrated = new_mt;
    }
    NSUInteger copy_only = NSNotFound;
    if (!o->compressed) {
        copy_only = [old_list indexOfObjectIdenticalTo:base];
        if (copy_only == NSNotFound) {
            NSUInteger best_sz = 0;
            for (NSUInteger i = 0; i < old_list.count; i++) {
                NSUInteger s = old_list[i].allocatedSize;
                if (copy_only == NSNotFound || s > best_sz) { best_sz = s; copy_only = i; }
            }
        }
    }
    for (NSUInteger i = 0; i < old_list.count; i++) {
        id<MTLTexture> old_mt = old_list[i], new_mt = new_list[i];
        int was_zp = zp_take(old_mt) != nil;
        if (was_zp || (o->compressed ? !fam_is_valid(old_mt) : i != copy_only)) continue;
        id<MTL4ComputeCommandEncoder> b = blit();
        NSUInteger slices = old_mt.textureType == MTLTextureType3D ? 1 : old_mt.arrayLength * (old_mt.textureType == MTLTextureTypeCube || old_mt.textureType == MTLTextureTypeCubeArray ? 6 : 1);
        for (NSUInteger l = 0; l < old_mt.mipmapLevelCount; l++) {
            NSUInteger w = MAX(old_mt.width >> l, 1u), h = MAX(old_mt.height >> l, 1u), z = old_mt.textureType == MTLTextureType3D ? MAX(old_mt.depth >> l, 1u) : 1;
            if (old_mt.textureType == MTLTextureType3D)
                enc_b_copy_texture(b, old_mt, 0, l, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, z), new_mt, 0, l, MTLOriginMake(0, 0, 0));
            else for (NSUInteger s = 0; s < slices; s++)
                enc_b_copy_texture(b, old_mt, s, l, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, 1), new_mt, s, l, MTLOriginMake(0, 0, 0));
        }
        tex_wf_note_id(new_mt);
    }
    os_unfair_lock_lock(&g_smu);
    for (NSUInteger i = 0; i < old_list.count; i++) own_rename_locked(old_list[i], new_list[i], 0);
    own_epoch();
    os_unfair_lock_unlock(&g_smu);
    if (o->compressed) { o->compressed = 0; comp_fam_del((__bridge void *)o); atomic_fetch_sub(&g_image_heap_comp_n, 1); }
    for (NSUInteger i = 0; i < old_list.count; i++) {
        ua_upgrade(old_list[i], new_list[i]);
        tu_upgrade(old_list[i], new_list[i]);
        defer_obj_release(old_list[i]);
    }
    args_dirty_all();
    static int logged;
    if (logged++ < 8) MLOG("resolution family migrated: pool=%p+%#llx format %#x usage +%#lx (%lu sibling(s), %.1f MB)", (const void *)t->pool, (unsigned long long)t->off, t->d.format, (unsigned long)add_usage, (unsigned long)old_list.count, capacity / 1048576.0);
    return migrated;
}
// Distinct compressible or uncompressed IMAGE descriptions at one NVN address alias physical memory, even while all their descriptor objects are live (LM3 / Indiana Jones resolution families).
// Single-description storage keeps the ordinary allocation. Families share an exact-sized placement heap, found through the existing alias table rather than a pool-lifetime owner.
// CPU-visible families qualify when their backing storage has no CPU-written initial bytes (so CPU-initialized textures keep tex_init_fill). Multi-mip families start uncompressed so
// level-0 clears cannot leave stale compressed blocks in coarser levels. Different formats, offsets, block-compressed, sparse-tiled, linear, display, layered and multisample images keep their existing path.
// A changed layout is initialized by its GPU writer. Creating its descriptor must not zero another alias's live content in the earlier upload batch.
static id<MTLTexture> image_texture(const tex_t *t, MTLTextureDescriptor *d0) {
    if (!family_shape(t) || !t->pool->mem) return nil;
    // Resolution families keep Metal's lossless compression by default (DM_NVN_FAMILY_NOCOMPRESS=1 forces uncompressed). Each family heap tracks the geometry whose compressed blocks
    // currently live in it (valid_wh): cross-size render-pass loads clear to 0 instead of decoding another size's compressed blocks (ASTRAL CHAIN's 1600x900 HDR glow after the 1440x810
    // pause menu, and Ocarina of Time's bloom chain), partial cross-size writes zero first, and cross-size reads return zeros without disturbing the live size
    int nocomp = fam_nocomp() || g_ipool_rw_walk || t->d.levels > 1;
    MTLTextureDescriptor *d = d0; if (nocomp) { d = [d0 copy]; d.allowGPUOptimizedContents = NO; }
    MTLSizeAndAlign need = [g_dev heapTextureSizeAndAlignWithDescriptor:d];
    if (!need.size) return nil;
    __block NvImageHeap *owner = nil; __block MTLTextureUsage owner_usage = d.usage; MTLTextureDescriptor *largest = d; NSUInteger capacity = need.size; int family = 0, multi_mip = t->d.levels > 1;
    uint64_t max_guest_sz = t->L.size;
    os_unfair_lock_lock(&g_smu);
    own_alias_at_locked(t->pool, t->off, ^(const alias_key *k, id shared) {   // the shared textures that start at this offset (the owner's index)
        if (k->d.format != t->d.format) return;
        id<MTLTexture> other = shared;
        NvImageHeap *o = objc_getAssociatedObject(other, &g_image_heap_owner_key);
        // Metal omits ShaderAtomic from usage; tex_desc gives every writable R32 integer image that capability.
        MTLTextureUsage usage = other.usage | (tex_atomic_capable(other) ? MTLTextureUsageShaderAtomic : 0);
        // Also reuse an existing family heap whose usage was upgraded to a superset of d.usage (e.g. fam_decompress adding PixelFormatView or ShaderWrite).
        if (!o || (usage & d.usage) != d.usage) return;
        NSUInteger req = need.size;
        if (usage != d.usage || (!nocomp && !o->compressed)) {
            MTLTextureDescriptor *cand = [d0 copy];
            cand.usage = usage;
            if (!o->compressed) cand.allowGPUOptimizedContents = NO;
            req = [g_dev heapTextureSizeAndAlignWithDescriptor:cand].size;
        }
        if (req && o->heap.size >= req && (!owner || o->heap.size < owner->heap.size)) { owner = o; owner_usage = usage; }
    });
    if (owner && (owner_usage != d.usage || (!nocomp && !owner->compressed))) {
        if (d == d0) d = [d0 copy];
        d.usage = owner_usage;
        if (!owner->compressed) d.allowGPUOptimizedContents = NO;
    }
    if (!owner) {
        image_desc_loc lk = {(uint64_t)(uintptr_t)t->pool, t->off};
        const image_desc_ent *head = nvn_hm_get(&g_image_desc_loc, &lk);
        for (const image_desc_ent *e = head; e; e = e->loc_next) {
            if (e->t.d.format != t->d.format) continue;
            if (e->t.d.width != t->d.width || e->t.d.height != t->d.height) family = 1;
            if (e->t.L.size > max_guest_sz) max_guest_sz = e->t.L.size;
            if (e->t.d.levels > 1) multi_mip = 1;
        }
        if (family) {
            if (multi_mip && !nocomp) {
                nocomp = 1; d = [d0 copy]; d.allowGPUOptimizedContents = NO;
                need = [g_dev heapTextureSizeAndAlignWithDescriptor:d];
                if (!need.size) { os_unfair_lock_unlock(&g_smu); return nil; }
                largest = d; capacity = need.size;
            }
            for (const image_desc_ent *e = head; e; e = e->loc_next) {
                const tex_t *other = &e->t;
                if (other->d.format != t->d.format) continue;
                MTLTextureDescriptor *od = tex_desc(other, 0); if (!od) continue;
                if (nocomp) od.allowGPUOptimizedContents = NO;
                MTLSizeAndAlign sz = [g_dev heapTextureSizeAndAlignWithDescriptor:od];
                if (sz.size > capacity) { capacity = sz.size; largest = od; }
            }
        }
    }
    os_unfair_lock_unlock(&g_smu);
    int fresh = !owner;
    if (fresh) {
        if (!family) return nil;
        // On a CPU-visible non-virtual pool, keep the ordinary tex_init_fill path if guest storage holds non-zero CPU initial texels.
        if (!(t->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL)) && !fmt_depth(t->d.format) && t->mem && max_guest_sz) {
            uint64_t avail = t->off >= 0 && (uint64_t)t->off < t->pool->size ? t->pool->size - (uint64_t)t->off : 0;
            uint64_t check_sz = MIN(max_guest_sz, avail);
            if (check_sz && ((t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED) || nvn_flushed(t->mem, check_sz)) && mem_any(t->mem, check_sz)) return nil;
        }
        int reused; id<MTLHeap> heap = rh_heap(capacity, d.storageMode, d.cpuCacheMode, d.hazardTrackingMode, &reused); if (!heap) return nil;   // from the recycled heaps
        owner = [NvImageHeap new]; owner->heap = heap; owner->compressed = (uint8_t)!nocomp; atomic_store_explicit(&owner->valid_wh, 0, memory_order_relaxed);
        if (owner->compressed) { comp_fam_add((__bridge void *)owner, t->pool, t->off, t->d.format); atomic_fetch_add(&g_image_heap_comp_n, 1); }
        atomic_fetch_add(&g_image_heap_n, 1);
    }
    id<MTLTexture> mt = [owner->heap newTextureWithDescriptor:d offset:0]; if (!mt) return nil;
    objc_setAssociatedObject(mt, &g_image_heap_owner_key, owner, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    res_add(mt);
    if (fresh) {
        // Initialize the whole family, including storage outside a first-used small resolution. Only a new heap is zeroed; later descriptors alias its existing bytes.
        id<MTLTexture> zero = largest == d ? mt : [owner->heap newTextureWithDescriptor:largest offset:0];
        if (!zero) return nil;
        objc_setAssociatedObject(zero, &g_image_heap_owner_key, owner, OBJC_ASSOCIATION_RETAIN_NONATOMIC); tex_zero_fill(zero);
    }
    return mt;
}
// The host texture a texture already has, made and refreshed by nothing: for a texture whose storage is gone (a memory pool finalized, tex_mtl_ and tex_by_id). nil if it has none
static id<MTLTexture> tex_made(const tex_t *t) {
    int off = atomic_load(&g_sub_thread_set) && !on_sub_thread();
    id have = (!off && g_pool_walk) ? (__bridge id)own_peek_ref(t->serial) : tex_get(t->serial);
    if ([have isKindOfClass:[NvPkg class]]) return pkg_tex_for((NvPkg *)have, t, off, 1);
    return have;
}
// The NVN level that level 0 of base, the host texture tex_made or tex_mtl gave for t, stands for: a sparse texture whose finer levels are not mapped is bound as the view of its levels
// from the first mapped one on (sparse_view), so NVN level l is that view's level l - vbase. 0 for every other texture
static unsigned tex_level_shift(const tex_t *t, id<MTLTexture> base) {
    id have = (__bridge id)own_peek_ref(t->serial);
    if (![have isKindOfClass:[NvPkg class]]) return 0;
    NvPkg *pk = have; return pk->view && pk->view == base ? (unsigned)pk->vbase : 0;
}
// The host texture for a copy or a clear, which names its levels as NVN does: a sparse texture bound from a coarser level (sparse_view) is copied through the texture its view is of, all
// of its levels. Through the view, a copy into level 0 of a texture bound from level 1 went to level 1, and gsb_store found a host texture narrower than the texture (Densha de GO!!
// Hashiro Yamanote Line streams the finer levels of its sparse ASTC textures in by copies, GitHub #2350)
static id<MTLTexture> tex_mtl_all(const tex_t *t) { id<MTLTexture> mt = tex_mtl_replay(t); return mt && tex_level_shift(t, mt) ? mt.parentTexture : mt; }
// NVN formats whose Metal format is the other one of an sRGB / linear pair (g_pfv_srgb) of a format's Metal format: up to 4, zero-terminated (an RGBA8 texture has RGBA8_SRGB and RGBX8_SRGB)
static const uint8_t *srgb_twins(uint32_t f) {
    static uint8_t tw[256][5]; static dispatch_once_t once;
    dispatch_once(&once, ^{
        for (int a = 1; a < 256; a++) { uint32_t pa = 0, pb = 0; uint8_t sw[4]; int n = 0;
            if (rgb3_comp_bytes(a) || !nvn_fmt_to_mtl(a, &pa, sw) || !pa) continue;
            for (int b = 1; b < 256 && n < 4; b++) {
                if (b == a || rgb3_comp_bytes(b) || !nvn_fmt_to_mtl(b, &pb, sw) || !pb || pa == pb) continue;
                if (pf_is_srgb_pair((MTLPixelFormat)pa, (MTLPixelFormat)pb)) tw[a][n++] = (uint8_t)b;
            }
        }
    });
    return f < 256 ? tw[f] : tw[0];
}
// A shorter mip chain can describe the same leading levels of a block-linear 2D texture.
// STORM 3 records uploads and then reinitializes the texture with fewer levels at the same pool offset before submitting.
// STORM 4 does the same with uncompressed BGR565 colour maps, so any colour format qualifies; a depth format is left to the depth paths.
static id<MTLTexture> tex_mip_prefix(const tex_t *t, const alias_key *key) {
    if (!t->mem || !t->pool || !(t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) ||
        (t->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) ||
        t->d.target != NVN_TEXTURE_TARGET_2D || fmt_depth(t->d.format) ||
        (t->d.flags & (NVN_TEXTURE_FLAGS_SPARSE | NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET))) return nil;

    NSUInteger levels = MAX(t->d.levels, 1u);
    __block id<MTLTexture> parent = nil;
    __block alias_key parent_key;
    os_unfair_lock_lock(&g_smu);
    own_alias_at_locked(t->pool, t->off, ^(const alias_key *k, id shared) {
        if (parent || k->d.levels <= levels) return;
        nvn_texdesc d = k->d;
        d.levels = key->d.levels;
        if (memcmp(&d, &key->d, sizeof d)) return;
        nvn_texlayout layout;
        nvn_tex_layout(&k->d, &layout);
        if (layout.tileH != t->L.tileH || layout.tileD != t->L.tileD) return;
        id<MTLTexture> base = shared;
        if (base.mipmapLevelCount < levels) return;
        parent = base;
        parent_key = *k;
    });
    os_unfair_lock_unlock(&g_smu);
    if (!parent) return nil;

    id<MTLTexture> view = [parent newTextureViewWithPixelFormat:parent.pixelFormat textureType:parent.textureType
                                                       levels:NSMakeRange(0, levels) slices:NSMakeRange(0, 1) swizzle:parent.swizzle];
    return view && own_view_put(t->serial, &parent_key, view) ? view : nil;
}
// The usage of a buffer texture's view: every use the guest may make of it, whatever its IMAGE flag. A view on its pool's buffer has no lossless compression for the write and
// format-view usages to cost (measured on an M6: reads of R32F, R32UI, RGBA8, RGBA16F and RGBA32F views over 64 MB the same with and without them, within run-to-run noise), and
// its NVN texture objects share one view (tex_mtl_), the IMAGE ones among them: made with read usage alone, the first image write or format view of a view another object made
// first rebuilt it (tex_upgrade). Metal makes no writable BGRA8Unorm texture buffer (its validation refuses one; every other format the host maps takes the write usage)
// Buffer texture (TARGET_BUFFER): a texture-buffer view directly on the memory pool buffer (zero copy; the GPU reads the pool's current content at execution time, as NVN does).
// Not made resident here: tex_mtl_ does that once it is the one the storage shares
@interface NvSparseTbuf : NSObject {
@public
    id<MTLBuffer> buf;
    uint64_t seq, vgen, stamp, wseen, wphys_seen, wsh_seen, wown, wframe, mapped_end;
    uint8_t sp_untracked;
}
@end
@implementation NvSparseTbuf
- (void)dealloc { if (buf) defer_obj_release(buf); }
@end
static char g_tbuf_sparse_key;
static id<MTLTexture> tex_buffer(const tex_t *t) {
    uint32_t pf = 0; uint8_t swz[4]; int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    void *mb; uint64_t mo;
    if (rgb3_comp_bytes(t->d.format) || !nvn_fmt_to_mtl(t->d.format, &pf, swz) || !pf || !bpb) { RED_ONCE(36, "buffer texture format %#x not mapped", t->d.format); return nil; }
    NSUInteger tw = t->d.width;   // clipped when declared past the mapped Metal buffer holding its start (Metal texture_buffer returns 0 and drops writes out of bounds, matching unmapped Switch sparse pages)
    uint64_t need = (uint64_t)t->d.width * (uint64_t)bpb;
    if (t->mem && !mtl_addr((uint64_t)t->mem, need, &mb, &mo)) {
        uint64_t mapped_end = 0;
        int handled_sparse = 0;
        if (t->pool && nvn_sparse_pool(t->pool) && need && nvn_sparse_copy_tbuf(t->pool, (uint64_t)t->mem, need, NULL, &mapped_end)) {
            NSUInteger mtw = (NSUInteger)(mapped_end / (uint64_t)bpb);
            uint64_t copy_bytes = (uint64_t)mtw * (uint64_t)bpb;
            if (!copy_bytes) return nil;
            NSUInteger al_ = tbuf_view_align((MTLPixelFormat)pf);
            // If all mapped bytes fit in one contiguous mapped run (including trailing alignment), keep a zero-copy view.
            void *smb = NULL; uint64_t smo = 0;
            int one_run = mtl_addr((uint64_t)t->mem, copy_bytes, &smb, &smo);
            if (one_run) {
                id<MTLBuffer> sb0 = (__bridge id<MTLBuffer>)smb;
                NSUInteger lead0 = (NSUInteger)(smo % al_);
                NSUInteger row0 = (NSUInteger)((copy_bytes + lead0 + al_ - 1) / al_ * al_);
                if (lead0 % (NSUInteger)bpb == 0 && smo - lead0 + row0 <= sb0.length) {
                    mb = smb; mo = smo; tw = mtw; handled_sparse = 1;
                } else {
                    one_run = 0;
                }
            }
            if (!one_run) {
                NSUInteger row_ = (NSUInteger)((copy_bytes + al_ - 1) / al_ * al_);
                id<MTLBuffer> sb = [g_dev newBufferWithLength:row_ options:MTLResourceStorageModeShared];
                if (!sb) { RED_ONCE(39, "cannot create sparse buffer texture: %u elements format %#x", t->d.width, t->d.format); return nil; }
                uint64_t vg = nvn_sparse_gen(), stmp = nvn_dirty_now();
                uint64_t sp_phys = nvn_dirty_sparse_phys_writes(), sh_gen = nvn_sparse_shadow_gen(), sw = nvn_dirty_sparse_writes();
                nvn_sparse_copy_tbuf(t->pool, (uint64_t)t->mem, copy_bytes, (uint8_t *)sb.contents, NULL);
                int tracked = nvn_sparse_protect(t->pool, (uint64_t)t->mem, copy_bytes);
                res_add(sb);
                MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:(MTLPixelFormat)pf width:mtw resourceOptions:sb.resourceOptions
                                                                                                 usage:tbuf_usage((MTLPixelFormat)pf)];
                id<MTLTexture> mt = [sb newTextureWithDescriptor:d offset:0 bytesPerRow:row_];
                if (!mt) { defer_obj_release(sb); RED_ONCE(39, "cannot create sparse buffer texture: %u elements format %#x", t->d.width, t->d.format); return nil; }
                NvSparseTbuf *stb = [NvSparseTbuf new];
                stb->buf = sb; stb->seq = nvn_sparse_log_seq(t->pool); stb->vgen = vg; stb->stamp = stmp;
                stb->wseen = sw; stb->wphys_seen = sp_phys; stb->wsh_seen = sh_gen; stb->wown = nvn_dirty_own_writes();
                stb->wframe = atomic_load(&g_cur_frame); stb->mapped_end = mapped_end; stb->sp_untracked = (uint8_t)!tracked;
                objc_setAssociatedObject(mt, &g_tbuf_sparse_key, stb, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
                return mt;
            }
        }
        uint64_t plo = 0, phi = 0;
        uint64_t clamped = !handled_sparse && mtl_pool_span((uint64_t)t->mem, &plo, &phi) && phi > (uint64_t)t->mem && need > phi - (uint64_t)t->mem ? phi - (uint64_t)t->mem : 1;
        if (handled_sparse) {
            // Already resolved to mb, mo, tw above.
        } else if (mtl_addr((uint64_t)t->mem, clamped, &mb, &mo) || (clamped > 1 && mtl_addr((uint64_t)t->mem, 1, &mb, &mo))) {
            id<MTLBuffer> b_ = (__bridge id<MTLBuffer>)mb;
            NSUInteger al_ = tbuf_view_align((MTLPixelFormat)pf), lead_ = (NSUInteger)(mo % al_);
            uint64_t avail = b_.length > mo - lead_ ? ((b_.length - (mo - lead_)) / al_) * al_ : 0;
            tw = avail > lead_ ? (NSUInteger)((avail - lead_) / (uint64_t)bpb) : 0;
            static int once; if (!once++) MLOG("buffer texture %p declared with %u elements of format %#x, past the buffer that holds it: viewed with the %lu that fit (later cases are not logged)", t->mem, t->d.width, t->d.format, (unsigned long)tw);
            if (!tw) return nil;
        } else if (t->pool && nvn_sparse_pool(t->pool) && nvn_vpool_unmapped((uint64_t)t->mem)) {
            // Every page in [t->mem, t->mem + need) of this sparse pool is currently unmapped (nvn_sparse_copy_tbuf above found none):
            // returning nil leaves the texture uncached so later MapVirtual calls materialize it, while callers bind the all-zero dummy
            // texture buffer (reads 0, drops stores), matching Switch sparse semantics and sparse_buf_tex_refresh().
            static int sp_tbuf_noted;
            if (!sp_tbuf_noted) {
                sp_tbuf_noted = 1;
                MLOG("buffer texture %p (%llu bytes, format %#x) lies on unmapped pages of a sparse pool: treated as empty (reads 0, drops stores)",
                     t->mem, (unsigned long long)need, t->d.format);
            }
            return nil;
        } else {
            void nvn_vpool_note(uint64_t, char *, size_t); char nb[256] = ""; nvn_vpool_note((uint64_t)t->mem, nb, sizeof nb);
            RED_ONCE(37, "buffer texture storage is not in a memory pool (%p, %llu bytes, format %#x)%s", t->mem, (unsigned long long)need, t->d.format, nb);
            return nil;
        }
    } else if (!t->mem) {
        RED_ONCE(37, "buffer texture storage is not in a memory pool (%p, %llu bytes, format %#x)", t->mem, (unsigned long long)need, t->d.format);
        return nil;
    }
    id<MTLBuffer> b = (__bridge id<MTLBuffer>)mb;
    NSUInteger al = tbuf_view_align((MTLPixelFormat)pf);
    // Metal makes a buffer texture only at an offset of its buffer that is a multiple of the device's alignment for the format (16 bytes on an M4 Pro, more on an iPhone), and the GPU
    // addresses a view made below it from the boundary below its offset (measured on an M4 Pro: R32Float views at offsets 4, 8 and 12 read elements 0, 0 and 0 instead of 1, 2 and 3,
    // shared and private buffers, bound directly or in an argument buffer; R32 image writes at offset 8 landed two elements early, Assassin's Creed II, GitHub PR #1399). Unreal puts
    // buffer textures at 4-, 8- and 12-byte offsets in its pools (Octopath Traveler 0: offset 0x168; FINAL FANTASY RESONANCE's particle data). So the view starts at that boundary,
    // wider by the elements in between (tbuf_lead), and every shader access moves its coordinates by them, from the shader's offset table (the translator's
    // TranslationFlags.MetalBufferImageBias): an image slot, a texture slot, and each element of an array of buffer textures. An access with no table entry (past the table's
    // DMSH_TBIAS_SLOTS) reads an aligned copy (tbuf_shadow). Below the element size the view stays a dummy
    NSUInteger lead = (NSUInteger)(mo % al);
    if (lead % (NSUInteger)bpb) { RED_ONCE(38, "buffer texture offset %#llx not aligned to its %d-byte elements", (unsigned long long)mo, bpb); return nil; }
    NSUInteger w = tw + lead / (NSUInteger)bpb, row = (w * (NSUInteger)bpb + al - 1) / al * al;
    if (mo - lead + row > b.length) { RED_ONCE(166, "buffer texture at pool offset %#llx, %lu elements of format %#x, ends too near its pool buffer's end for a view from the %lu-byte boundary below: the slot reads 0",
                                              (unsigned long long)mo, (unsigned long)t->d.width, t->d.format, (unsigned long)al); return nil; }
    if (lead) { static int once; if (!once++) MLOG("buffer texture at pool offset %#llx, below Metal's %lu-byte alignment: viewed from %#llx, its coordinates moved by %lu elements (first case)", (unsigned long long)mo, (unsigned long)al, (unsigned long long)(mo - lead), (unsigned long)(lead / (NSUInteger)bpb)); }
    MTLTextureDescriptor *d = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:(MTLPixelFormat)pf width:w resourceOptions:b.resourceOptions
                                                                                     usage:tbuf_usage((MTLPixelFormat)pf)];
    id<MTLTexture> mt = [b newTextureWithDescriptor:d offset:mo - lead bytesPerRow:row];
    if (!mt) RED_ONCE(39, "cannot create buffer texture: %u elements format %#x", t->d.width, t->d.format);
    return mt;
}
static id<MTLTexture> sparse_buf_tex_refresh(const tex_t *t, id<MTLTexture> cur, id<MTLTexture> root, int retired) {
    // Buffer-backed textures (TARGET_BUFFER and LINEAR / LINEAR_RENDER_TARGET) in a sparse virtual pool view a mapped run's MTLBuffer directly.
    // When vrun_set merges or splits that run (mtl_pool_replace) or remaps its pages, rebuild the view onto the new run buffer and retire the old texture,
    // or drop it when the pages are unmapped so the replaced run buffer is released instead of staying pinned.
    if (t->d.target == NVN_TEXTURE_TARGET_BUFFER) {
        int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
        void *mb = NULL; uint64_t mo = 0;
        uint64_t need = bpb ? (uint64_t)t->d.width * (uint64_t)bpb : 0;
        NvSparseTbuf *stb = objc_getAssociatedObject(root, &g_tbuf_sparse_key);
        if (stb) {
            uint64_t lseq = nvn_sparse_log_seq(t->pool);
            uint64_t sp_phys = nvn_dirty_sparse_phys_writes(), sh_gen = nvn_sparse_shadow_gen(), sw = nvn_dirty_sparse_writes();
            uint64_t fnow = atomic_load(&g_cur_frame);
            int map_chg = lseq != stb->seq;
            int cpu_chg = stb->sp_untracked || sp_phys != stb->wphys_seen ||
                          (sh_gen != stb->wsh_seen && nvn_sparse_shadow_since(t->pool, (uint64_t)(uintptr_t)t->mem, need, stb->stamp));
            if (!map_chg && !cpu_chg) { stb->wsh_seen = sh_gen; stb->wseen = sw; return cur; }
            if (!need || !bpb || !t->mem) { own_drop_object(root); return nil; }
            if (!mtl_addr((uint64_t)(uintptr_t)t->mem, need, &mb, &mo)) {
                uint64_t mapped_end = 0;
                int has = t->pool && nvn_sparse_pool(t->pool) && nvn_sparse_copy_tbuf(t->pool, (uint64_t)(uintptr_t)t->mem, need, NULL, &mapped_end);
                if (!has) { own_drop_object(root); return nil; }
                int dirty = stb->sp_untracked || (mapped_end != stb->mapped_end) ||
                            nvn_sparse_since(t->pool, (uint64_t)(uintptr_t)t->mem, need, stb->vgen, stb->stamp);
                if (!dirty) {
                    stb->seq = lseq;
                    stb->wseen = sw;
                    stb->wphys_seen = sp_phys;
                    stb->wsh_seen = sh_gen;
                    stb->wown = nvn_dirty_own_writes();
                    stb->wframe = fnow;
                    return cur;
                }
            }
            id<MTLTexture> fresh = tex_buffer(t);
            if (!fresh) { own_drop_object(root); return nil; }
            res_add(fresh);
            own_upgrade(root, fresh, t->serial, retired ? nil : fresh);
            if (stb->buf) { defer_obj_release(stb->buf); stb->buf = nil; }
            defer_obj_release(root);
            return fresh;
        }
        int direct_full = bpb && t->mem && mtl_addr((uint64_t)(uintptr_t)t->mem, need, &mb, &mo);
        int direct_head = !direct_full && bpb && t->mem && mtl_addr((uint64_t)(uintptr_t)t->mem, 1, &mb, &mo);
        uint64_t mapped_end = 0;
        int sparse_more = !direct_full && bpb && t->mem && t->pool && nvn_sparse_pool(t->pool) && need &&
                          nvn_sparse_copy_tbuf(t->pool, (uint64_t)(uintptr_t)t->mem, need, NULL, &mapped_end);
        NSUInteger al = tbuf_view_align(root.pixelFormat);
        uint64_t root_span = bpb ? (uint64_t)root.width * (uint64_t)bpb : 0;
        uint64_t lead = (direct_full || direct_head) ? (uint64_t)(mo % al) : 0;
        uint64_t root_bytes = root_span > lead ? root_span - lead : 0;
        int fits_cur = direct_full || (direct_head && (!sparse_more || mapped_end <= root_bytes));
        if (!direct_full && !direct_head && !sparse_more) { own_drop_object(root); return nil; }
        if (fits_cur && (direct_full || direct_head) && root.buffer == (__bridge id<MTLBuffer>)mb && root.bufferOffset == mo - mo % al) return cur;
        id<MTLTexture> fresh = tex_buffer(t);
        if (!fresh) { own_drop_object(root); return nil; }
        res_add(fresh);
        own_upgrade(root, fresh, t->serial, retired ? nil : fresh);
        defer_obj_release(root);
        return fresh;
    }
    void *mb = NULL; uint64_t mo = 0;
    NSUInteger row = root.bufferBytesPerRow, al = tbuf_align([g_dev minimumLinearTextureAlignmentForPixelFormat:root.pixelFormat]);
    if (!t->mem || !row || !mtl_addr((uint64_t)(uintptr_t)t->mem, (uint64_t)row * root.height, &mb, &mo) || (al && mo % al)) {
        own_drop_object(root); return nil;
    }
    if (root.buffer == (__bridge id<MTLBuffer>)mb && root.bufferOffset == mo) return cur;
    id<MTLBuffer> b = (__bridge id<MTLBuffer>)mb;
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:root.pixelFormat width:root.width height:root.height mipmapped:NO];
    d.resourceOptions = b.resourceOptions;
    d.usage = root.usage | (tex_atomic_capable(root) ? MTLTextureUsageShaderAtomic : 0);
    id<MTLTexture> fresh = [b newTextureWithDescriptor:d offset:mo bytesPerRow:row];
    if (!fresh) { own_drop_object(root); return nil; }
    res_add(fresh);
    id<MTLTexture> fresh_view = nil;
    if (cur != root) {
        fresh_view = [fresh newTextureViewWithPixelFormat:cur.pixelFormat textureType:cur.textureType levels:NSMakeRange(0, fresh.mipmapLevelCount) slices:NSMakeRange(0, fresh.arrayLength) swizzle:cur.swizzle];
        if (!fresh_view) { defer_obj_release(fresh); own_drop_object(root); return nil; }
    }
    own_upgrade(root, fresh, t->serial, fresh_view ? fresh_view : fresh);
    defer_obj_release(root);
    return fresh_view ? fresh_view : fresh;
}
static void *tex_mtl_resolve(const tex_t *ct, int *in_storage, int retired, id<MTLTexture> __strong *owned) {
    tex_t *t = (tex_t *)ct;
    if (!t || !t->serial) return NULL;
    if (on_sub_thread()) cpu_unc_drop();
    // Off the submit thread nothing is uploaded or synced: the upload batch is the submit thread's (up_owner_check). Whether a texture is taken from its storage is decided here, on
    // what this one look finds; another thread can change it at any time (the submit thread marks it CPU-written), so no caller's earlier look can decide for it. Tears of the
    // Kingdom's bake::ModuleMgr reads textures with ReadTexels on its own thread: mtl_read_texels found one not taken from its storage, the submit thread then marked it CPU-written,
    // and here it took the packaged path and uploaded on the reader's thread, which aborted (GitHub issue #1814)
    int off = atomic_load(&g_sub_thread_set) && !on_sub_thread();
    if (t->magic != MAGIC('T', 'E', 'X', 0)) { RED_ONCE(70, "texture object no longer valid (magic %#x, first case ser=%llu): no MTLTexture created", t->magic, (unsigned long long)t->serial); return NULL; }
    // t->pool is the game's object, named by a copy of the texture that an ID or a record keeps past its life: nvnMemoryPoolFinalize clears the magic, and the game then frees the memory, which
    // then reads as anything. Everything below reads it: garbage in its vp sent an upload through a page table that was never there (nvn_sparse_protect, FINAL FANTASY RESONANCE, GitHub issue #934)
    if (t->pool && t->pool->magic != MAGIC('P', 'O', 'O', 'L')) {
        id<MTLTexture> made = tex_made(t);
        static uint64_t n; if (n++ < 4) MLOG("texture of a memory pool that is gone ser=%llu %ux%u format %#x: %s (%llu so far)", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format,
                                             made ? "keeps its host texture, not refreshed" : "no host texture made", (unsigned long long)n);
        return tex_mtl_result(made, owned);
    }
    { void *mv_out = NULL; if (movie_tex_resolve(t, off, owned, &mv_out)) return mv_out; }
    int packaged = tex_from_storage(t);
    {   // Diagnostic DM_NVN_TEXINFO=WxH: log storage and description of textures of that size on first resolution (to tell whether two textures share storage and why they were not merged)
        static dispatch_once_t once; static int ti; static uint32_t tw, th;
        dispatch_once(&once, ^{ const char *e = getenv("DM_NVN_TEXINFO"); ti = e && sscanf(e, "%ux%u", &tw, &th) == 2; });
        if (ti && t->d.width == tw && t->d.height == th) {
            // ReadTexels can resolve a texture on a guest thread while replay collects matches for TEXRAW.
            static uint64_t last[64], n; static int nl;
            os_unfair_lock_lock(&g_texinfo_lk);
            if (!(t->d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) && g_texinfo_n < TEXINFO_MAX) {
                int i = 0; while (i < g_texinfo_n && g_texinfo_ser[i] != t->serial) i++;
                if (i == g_texinfo_n) g_texinfo_ser[g_texinfo_n++] = t->serial;
            }
            int seen = 0; for (int i = 0; i < nl; i++) if (last[i] == t->serial) seen = 1;
            int emit = !seen && (n++ < 40 || n % 600 == 0);
            if (emit) { if (nl < 64) last[nl++] = t->serial; else last[n % 64] = t->serial; }
            os_unfair_lock_unlock(&g_texinfo_lk);
            if (emit) {
                uint64_t nz = 0; if (t->mem && t->L.size <= (64u << 20)) { uint8_t *m = t->mem, *part = NULL;   // non-zero bytes in guest memory: content the CPU wrote (a sparse pool's texture through its page table)
                    if (t->pool && nvn_sparse_pool(t->pool) && (part = malloc(t->L.size))) { nvn_sparse_copy(t->pool, part, (uint64_t)(uintptr_t)t->mem, t->L.size); m = part; }
                    for (uint64_t i = 0; i < t->L.size; i++) nz += m[i] != 0;
                    free(part); }
                MLOG("TEXINFO ser=%llu swizzled=%d has_layout=%d mem=%p pool=%p(%#x) off=%#llx target=%d format=%#x flags=%#x samples=%d %ux%ux%u levels=%u stride=%u pkg_layout=%#x storage %llu bytes non-zero %llu",
                     (unsigned long long)t->serial, packaged, t->has_layout, t->mem, t->pool, t->pool ? t->pool->flags : 0, (unsigned long long)t->off, t->d.target, t->d.format, t->d.flags, t->d.samples,
                     t->d.width, t->d.height, t->d.depth, t->d.levels, t->d.stride, t->d.pkg_layout, (unsigned long long)t->L.size, (unsigned long long)nz); }
        }
    }
    id have = (!off && g_pool_walk) ? (__bridge id)own_peek_ref(t->serial) : tex_get(t->serial);
    if (!packaged && !have && t->mem && on_sub_thread()) { int nvn_ft_written(const tex_t *); packaged = nvn_ft_written(t); }   // first use of a texture the CPU wrote since init without a flush (hle_nvn.c)
    if (!packaged && !have && on_sub_thread() && tex_cpu_content(t)) { mtl_tex_cpu_written(t); packaged = 1; }   // storage the CPU wrote before its first use (tex_cpu_content)
    if (!packaged && !have && on_sub_thread() && !(t->pool && nvn_sparse_pool(t->pool)) && t->mem && tex_storage_ok(t, tex_unc(t)) && pkg_shared(t)) {
        if (tex_unc(t)) cpu_unc_take(t);
        mtl_tex_cpu_written(t); packaged = 1;   // another texture (same format or sRGB / linear twin) already uploaded this storage as a package: join it instead of splitting
    }
    if (!packaged && !have && on_sub_thread() && linear_storage_ok(t)) {   // a linear texture no view on its buffer can take (iOS wants 64-byte rows; Axiom Verge's 8x8 RGBA8 linear textures have 32): uploaded, and again after CPU writes
        uint32_t pf; void *mb; uint64_t mo; size_t row;
        if (linear_fit(t, &pf, &mb, &mo, &row) == -1) {
            if (linear_gpu_may_write(t)) cpu_unc_take(t);   // the GPU's first write into its storage makes it a GPU texture (cpu_unc_drop)
            mtl_tex_cpu_written(t); packaged = 1;
        }
    }
    if (packaged) {
        NvPkg *pk = [have isKindOfClass:[NvPkg class]] ? have : nil;   // resolved as GPU-only before the CPU wrote it: dropped and rebuilt as packaged
        // Off the submit thread a reader takes the storage, which holds the content (and what the GPU wrote into it, gsb_store): uploading or rebuilding it here is the submit
        // thread's alone, and a texture uploaded already may lack the CPU's writes since
        if (off && in_storage) { *in_storage = 1; return NULL; }
        if (!pk && !have && !(t->pool && nvn_sparse_pool(t->pool)) && (pk = pkg_shared(t))) tex_put(t->serial, pk);   // another object over the same bytes (NvPkgRef)
        // Any other thread (the present thread) uses an uploaded one as it is: a present shows the content as of when the game queued it, which present_enqueue resolved there. Its
        // pages and mappings are not looked at here, so the submit thread's next look still finds a write since (pk->seen stays)
        if (off) {
            if (pk) return tex_mtl_result(pkg_tex_for(pk, t, 1, owned != NULL), owned);
            RED_ONCE(168, "texture ser=%llu taken from its storage resolved first off the submit thread: no host texture until the submit thread uploads it", (unsigned long long)t->serial);
            return NULL;
        }
        if (pk && pk->ps) { sparse_look(pk->ps, t); return tex_mtl_result(pk->tex, owned); }   // a placement sparse texture: its tiles follow the game's mappings
        if (!pk) { id<MTLTexture> made = nil; NvSparse *ps = sparse_make(t, 0, &made);
            if (ps) { pk = [NvPkg new]; pk->pool = t->pool; pk->fmt = t->d.format; pk->ps = ps; pk->tex = made; pk->sparse = 1; sparse_sync(ps, t, 1); tex_put(t->serial, pk); return tex_mtl_result(pk->tex, owned); } }
        if (pk) {   // Already uploaded: check the covered pages only if there has been a guest write since the last check
            if (!g_pool_walk) pk->used_tu = g_tu_now;   // a walk's lookup is not a use (pkg_evict_idle)
            if (atomic_load_explicit(&pk->wt_gen, memory_order_acquire) != pk->wt_flushed &&
                (!atomic_load_explicit(&g_sub_open, memory_order_relaxed) || pk->sub != g_pkg_sub_serial || !g_cb ||
                 atomic_load_explicit(&pk->wt_own_gen, memory_order_acquire) != pk->wt_own_flushed)) wt_flush_one_pkg(pk);
            if (gsb_held(t->mem, t->L.size)) return tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned);   // its storage lacks a GPU write this command buffer stores through any texture over those bytes (gsb_store): uploaded at its next use if the CPU wrote it
            uint64_t now = nvn_dirty_now(), own = nvn_dirty_own_writes();
            int tracked = pk->span != NULL;   // kept from the upload: a texture's pool stays registered while the texture lives
            // Looked at already in this submission: it keeps that look's texture. The queue's thread replays a submission after the game queued it, so the writes the game made
            // before are all in the first look, and a write another thread makes during the replay races the GPU's run of that submission on the console: every draw of it reading
            // the memory as of one moment after the submit is one of its outcomes. The next submission's first look finds the write (seen stays, and g_pkg_kept sends every cache
            // of the write generation through its check again, mtl_sub_begin), so nothing stays stale once the writer is done. Looking at each use fed on itself: a look that
            // found a few pages written took a texture and uploaded, the writer wrote a few more meanwhile, and the next draw's look found those (Ocarina of Time, 22 uploads of
            // one texture in one submission, docs/reference/frame-rate.md). A write by this thread is in order with the commands it replays and is looked for (own); outside a
            // submission (a present) every look reads the pages
            uintptr_t plo = (uintptr_t)t->mem, phi = plo + t->L.size;
            if (pk->hot_edge) pkg_prot_span(pk, t, &plo, &phi);
            int prot_written = !tracked || (now != pk->seen && phi > plo && nvn_dirty_since_span(pk->span, (const void *)plo, phi - plo, pk->stamp));
            int hot_written = !pk->sparse && pk->hot_edge &&
                              (!atomic_load_explicit(&g_sub_open, memory_order_relaxed) || pk->sub != g_pkg_sub_serial || pk->own != own) &&
                              pkg_hot_edges_changed(pk, t);
            int written = prot_written || hot_written;
            // Untracked storage needs a fresh upload in each submission, and after ordered writes, just like a range that is always dirty.
            int kept = written && !pk->sparse && atomic_load_explicit(&g_sub_open, memory_order_relaxed) && pk->sub == g_pkg_sub_serial && pk->own == own;
            int clean = !written || kept;
            // Only the pages it shares with other data, its bytes there as uploaded: clean, and no write generation started for a neighbour's writes (pkg_edges_clean protects
            // the storage again, so not while a page inside it is being written)
            if (kept && (pk->edge_n[0] || pk->edge_n[1]) && !pkg_inner_written(pk, t) && pkg_edges_clean(pk, t)) return tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned);
            if (kept) { now = pk->seen; pkg_kept_add(t->serial); } else if (!pk->sparse) { pk->sub = g_pkg_sub_serial; pk->own = own; }
            // Checked already in this submission: seen, wseen, and vseen stay those of that check, so a write or mapping another thread makes during replay is found at the next submission's
            if (pk->sparse && sparse_checked(pk)) {
                uint64_t sw = nvn_dirty_sparse_writes(), sg_ = nvn_sparse_gen();
                if (pk->sp_untracked || sw != pk->wseen || sg_ != pk->vseen) pkg_kept_add(t->serial);
                clean = 1; now = pk->seen;
            } else if (pk->sparse) {
                uint64_t sw = nvn_dirty_sparse_writes(), g = nvn_sparse_gen();
                clean = (!pk->sp_untracked && sw == pk->wseen && g == pk->vseen) || !nvn_sparse_since(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size, pk->vgen, pk->stamp);
                pk->wseen = sw; pk->vseen = g; pk->sub = g_pkg_sub_serial; pk->own = own;
            }
            pk->seen = now;
            // Images copied from a predecessor are only as good as its upload, and the report of a dropped batch comes after later uploads were encoded
            int whole = pk->part && pk->lost_gen != atomic_load(&g_up_lost_gen), lost_reup = 0;
            if (whole && clean) { clean = 0; lost_reup = 1; static int nl; if (nl++ < 8) MLOG("re-uploading a texture holding images copied from one uploaded before a batch was dropped ser=%llu", (unsigned long long)t->serial); }
            if (!clean && atomic_load_explicit(&g_up_lost_n, memory_order_relaxed) && up_lost_take(pk->tex)) whole = 1;
            if (clean && atomic_load_explicit(&g_up_lost_n, memory_order_relaxed) && up_lost_take(pk->tex)) { clean = 0; whole = 1; lost_reup = 1; uint64_t k = atomic_load(&g_up_lost_redo); if (k <= 3 || !atomic_load(&g_up_lost_n)) MLOG("re-uploading a texture whose upload was dropped ser=%llu (%llu in total, %d left in the record)", (unsigned long long)t->serial, (unsigned long long)k, atomic_load(&g_up_lost_n)); }
            if (clean) {
                if (dirtycheck() && !kept && !pk->sparse && !pk->stored && full_hash(t->mem, t->L.size) != pk->hash) { g_pkg_miss++; pkg_miss_report(pk, t, now); }
                return tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned);
            }
            if (!whole && !pk->sparse && pkg_edges_clean(pk, t)) return tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned);   // only the pages it shares with other data were written
            // Pool content changed (streamed assets written into the same storage, a movie frame): switch to another texture, as in-flight draws still read the old one. That is the spare
            // when the GPU is done with it (see NvPkg), else a new one; the old one becomes the spare (pkg_upload_ made nt resident)
            id<MTLTexture> reuse = nil;
            if (pk->spare) { uint64_t done = atomic_load(&g_done); if (pk->spare_fence <= done && pk->spare.usage == pk->tex.usage) reuse = pk->spare; }
            if (reuse && !own_object_free(reuse)) reuse = nil;   // serials that took it over (cpu_unc_drop) still draw it
            uint64_t st, vg = nvn_sparse_gen(), sw0 = nvn_dirty_sparse_writes(), b0 = g_bp_up_bytes, lg = atomic_load(&g_up_lost_gen), c0 = g_up_cpu_count, t0 = bp_now(); unsigned taken = 0;
            tex_t up = *t; if (pk->fmt) up.d.format = pk->fmt;
            id<MTLTexture> nt = pkg_upload_with_pk(&up, &st, reuse, pk->tex.usage, whole ? nil : pk->tex, whole ? NULL : pk, pk->span, pk->stamp, &taken);
            reup_note(pk, &up, taken, g_bp_up_bytes - b0, bp_now() - t0, g_up_cpu_count != c0);
            if (nt) { id<MTLTexture> old = pk->tex; pkg_replace_texture(pk, nt); pk->stored = 0; pk->movie_gen = 0; pk->part = taken != 0; if (!taken) pk->lost_gen = lg;
                if (old.parentTexture) defer_obj_unref(old);
                else {
                    if (pk->spare && pk->spare != nt) defer_obj_release(pk->spare);   // still in use, or of another shape: retired as before
                    pk->spare = old; pk->spare_fence = g_fence + 1; spare_note(pk);
                }
                if (pk->sparse) sparse_view(pk, &up);
                zb_report(&up, pk->sparse ? (unsigned)pk->vbase : 0, "re-upload");
                if (lost_reup) own_epoch(); else own_note(t->serial);
                pk->stamp = st; atomic_store_explicit(&pk->wt_stamp, st, memory_order_release); pk->vgen = pk->vseen = vg; pk->wseen = sw0; pk->sp_untracked = (uint8_t)g_up_sparse_untracked; pk->span = nvn_dirty_span(t->mem, t->L.size); pk->seen = st; g_pkg_reuploads++; pkg_hash_take(pk, &up); pkg_edges_take(pk, &up);
                atomic_store_explicit(&pk->wt_ok, wt_pkg_eligible(pk, &up), memory_order_release); }
            if (nt && !pk->sparse) { bcp_up_follow(&up, nt); ua_note_cpu_write(&up, nt); }   // the CPU's bytes reach the other side of a compressed-alias pair too
            if (nt && t->pool && t->L.size) own_alias_take_over_range(t->pool, t->off, t->off + (int64_t)t->L.size);
            return tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned);
        }
        pk = [NvPkg new];
        pk->sparse = t->pool && nvn_sparse_pool(t->pool); pk->vgen = pk->vseen = nvn_sparse_gen(); pk->wseen = nvn_dirty_sparse_writes(); pk->used_tu = g_tu_now; pk->mem = (uintptr_t)t->mem; pk->pool = t->pool; pk->size = t->L.size; pk->fmt = t->d.format;
        pk->lost_gen = atomic_load(&g_up_lost_gen);
        pk->sub = g_pkg_sub_serial; pk->own = nvn_dirty_own_writes();
        pk->tex = pkg_upload(t, &pk->stamp, nil, 0, nil, NULL, 0, NULL);
        if (!pk->tex) return NULL;
        pk->sp_untracked = (uint8_t)g_up_sparse_untracked;
        pk->span = nvn_dirty_span(t->mem, t->L.size);
        atomic_store_explicit(&pk->wt_stamp, pk->stamp, memory_order_release);
        pk->seen = pk->stamp; g_pkg_uploads++; pkg_hash_take(pk, t);   // "nothing written since" starts at the stamp: a write that faulted during the upload moved "now" past it
        pkg_edges_take(pk, t);
        if (pk->sparse) sparse_view(pk, t);
        zb_report(t, pk->sparse ? (unsigned)pk->vbase : 0, "upload");
        tex_put(t->serial, pk);
        if (!pk->sparse) { pkg_share_put(t, pk); atomic_store_explicit(&pk->wt_ok, wt_pkg_eligible(pk, t), memory_order_release); bcp_up_follow(t, pk->tex); ua_note_cpu_write(t, pk->tex); }   // the CPU's bytes reach the other side of a compressed-alias pair too
        if (t->pool && t->L.size) own_alias_take_over_range(t->pool, t->off, t->off + (int64_t)t->L.size);
        return tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned);
    }
    if ([have isKindOfClass:[NvPkg class]]) have = nil;   // a movie texture dropped back to non-packaged (e.g. buffer-backed linear): rebuild as an MTLTexture below
    // A view whose parent left the sharing table (upgraded, or evicted with its pool; a takeover leaves a held view's parent) no longer shares the storage's bytes: dropped,
    // live or finalized (its ghost entry), and made again below on what holds them now. serial_del took only a live entry, so a finalized serial kept resolving to the stale view
    // whenever making the new texture failed, and to any thread in between
    if (obj_is_tex(have) && ((id<MTLTexture>)have).parentTexture && own_view_drop_stale(t->serial, have)) {
        static int nstale; if (nstale++ < 4) MLOG("stale sRGB / linear view dropped ser=%llu format %lu (%d so far)", (unsigned long long)t->serial, (unsigned long)((id<MTLTexture>)have).pixelFormat, nstale);
        have = nil;
    }
    alias_key ak = tex_alias_key(t);
    if (!have) have = (retired && t->d.target == NVN_TEXTURE_TARGET_BUFFER) ? own_alias_take_retired(&ak) : own_alias_take(t->serial, &ak);   // retired buffer textures stay in g_alias without crowding g_ghost
    if (have && !off && t->pool && nvn_sparse_pool(t->pool) && obj_is_tex(have)) {
        id<MTLTexture> cur = (id<MTLTexture>)have, root = cur;
        while (root.parentTexture) root = root.parentTexture;
        if (root.buffer) {
            have = sparse_buf_tex_refresh(t, cur, root, retired);
            if (!have) return NULL;
        }
    }
    if (have) { if (!off && t->pool && nvn_sparse_pool(t->pool)) sparse_gpu_look(t, have); if (!g_pool_walk) tu_stamp(have, 0); return tex_mtl_result(have, owned); }   // its mappings are synced on the submit thread (sparse_sync)
    // A buffer texture's view is shared by storage as every other texture is: NVN texture objects over the same range with the same description are one view, kept by the sharing
    // table. Made per object, Unreal's transient buffer textures, built again every frame over the same ranges, added a view to the residency set each time: FINAL FANTASY
    // RESONANCE added and removed about 79,000 every 300 frames on an iPhone (0.8 ms of residency commits a frame), and their finalized objects (about 175 a frame) wrapped the
    // ghost table (GitHub issues #1061 and #2423). It has no sRGB / linear twin and nothing to fill
    if (t->d.target == NVN_TEXTURE_TARGET_BUFFER) {
        id<MTLTexture> mt = tex_buffer(t);
        if (!mt) return NULL;
        tex_meta_set(mt, t, TEX_META_BUFFER, 0);
        res_add(mt);
        id<MTLTexture> got = retired ? own_alias_publish_retired(&ak, mt) : own_alias_publish(t->serial, &ak, mt);
        if (got != mt) defer_obj_release(mt);   // another thread registered one over the same storage meanwhile: that one is shared
        return tex_mtl_result(got, owned);
    }
    id<MTLTexture> prefix = tex_mip_prefix(t, &ak);
    if (prefix) { if (!g_pool_walk) tu_stamp(prefix, 0); return tex_mtl_result(prefix, owned); }
    {   // NVN textures over the same storage share its bytes. One that differs from a shared texture only by the other format of an sRGB / linear pair is a view of it: as its own Metal
        // texture, Mario Kart World's Grand Prix movie (an RGBA8 render target the YUV pass writes, sampled by the composite through an RGBA8_SRGB texture) showed a frozen frame
        // The other formats of the pair are looked up directly (srgb_twins), with the rest of the key unchanged; the descriptor is built only when one is shared
        const uint8_t *tw = srgb_twins(ak.d.format); id<MTLTexture> v = nil;
        for (int j = 0; j < 4 && tw[j] && !v; j++) {
            alias_key k; memcpy(&k, &ak, sizeof k); k.d.format = tw[j];   // memcpy keeps the zeroed padding the table hashes
            id<MTLTexture> b = own_alias_peek(&k);   // borrowed: a texture the table lets go meanwhile is released only after the submission in flight
            if (!b) continue;
            MTLTextureDescriptor *d = tex_desc(t, 0);
            if (!d || d.sampleCount > 1 || (d.textureType != MTLTextureType2D && d.textureType != MTLTextureType2DArray)) break;
            if (b.pixelFormat == d.pixelFormat || tex_need_pfv(b.pixelFormat, d.pixelFormat) || b.textureType != d.textureType) continue;
            v = [b newTextureViewWithPixelFormat:d.pixelFormat textureType:b.textureType levels:NSMakeRange(0, b.mipmapLevelCount) slices:NSMakeRange(0, b.arrayLength) swizzle:b.swizzle];
            if (!v) continue;
            // The entry counts b as held from here on (count_add), so no takeover evicts it under the twin. b may have left the sharing table on another thread since the lookup
            // above (a pool's finalize on the game's thread, an upgrade): then the view is of a texture that no longer shares the storage's bytes, so it is never published (own_view_put
            // checks that k still names b, and marks k looked up, in the same hold of g_smu as the entry), and the next format of the pair or a texture of the twin's own is tried
            if (!own_view_put(t->serial, &k, v)) { v = nil; continue; }
        }
        if (v) { if (!g_pool_walk) tu_stamp(v, 0); return tex_mtl_result(v, owned); }
    }
    // A finalized (retired) descriptor whose storage in the sharing table is now held under another description (not an exact match, mip prefix, sRGB twin, or compressed-alias pair)
    // must not allocate a fresh zeroed Metal texture or evict the live replacement via alias_take_over.
    if (retired && !own_tex_live(t->serial) && own_alias_overlaps(&ak)) {
        tex_t pair;
        if (!bcp_find(t, &pair)) return NULL;
    }
    // A texture no thread has resolved, read off the submit thread: its storage holds its content (the GPU has written none, or it would be resolved), as the console reads it.
    // Made here, its host texture would be filled from neither (tex_init_fill and tex_zero_fill are the submit thread's), and it would keep it: its first use on the submit thread,
    // which decides whether it is taken from its storage (tex_cpu_content), would never come
    if (off && in_storage && tex_storage_readable(t)) { *in_storage = 1; return NULL; }
    int lin_unmapped = 0;
    id<MTLTexture> mt = tex_linear(t, &lin_unmapped); int tu = 0, tu_unheld = 0;
    if (lin_unmapped) return NULL;
    if (mt) tex_meta_set(mt, t, TEX_META_LINEAR, 0);
    if (!mt && t->pool && nvn_sparse_pool(t->pool)) {
        mt = sparse_gpu_make(t);   // a sparse GPU texture: only mapped tiles take memory, and tiles share physical pages across textures
        if (mt && (mt.usage & (MTLTextureUsageRenderTarget | MTLTextureUsageShaderWrite))) { tu = 1; tu_unheld = 1; }
    }
    if (!mt) {
        MTLTextureDescriptor *d = tex_desc(t, 0);
        if (!d) return NULL;
        if (rh_fits(t, d.usage)) { tu = 1; tu_unheld = 0; }   // a GPU-written target another one may draw over (tu_pass; bindless image-pool ShaderWrite targets are spared dynamically in tu_use_of when g_stat_ipool_builds > 0, and tu_pass_ex marks evicted treg entries so pool_walk keeps non-COMPRESSIBLE ones dummy until rewritten)
        mt = pair_texture(t, d);   // (neither filled: their storage is shared)
        if (!mt) mt = image_texture(t, d);
        if (mt) tex_meta_set(mt, t, TEX_META_GPU_ONLY, 0);
        if (!mt) { mt = rh_texture(t, d); if (!mt) mt = [g_dev newTextureWithDescriptor:d];
            if (mt) { res_add(mt); int filled = 0; if (!bcp_up_fill(t, mt)) { filled = tex_init_fill(t, mt); if (!filled) tex_zero_fill_rt(t, mt); }
                tex_meta_set(mt, t, filled ? TEX_META_INIT_FILL : TEX_META_GPU_ONLY, 0); } }   // a side of a compressed-alias pair takes the other side's bytes (bcp_up_fill)
        if (!mt) { RED_ONCE(2, "failed to create MTLTexture %ux%u format %#x target %d", t->d.width, t->d.height, t->d.format, t->d.target); return NULL; }
    }
    if (mt.allocatedSize >= (256u << 20)) { static int nb; if (nb++ < 20)   // the textures that take most of the GPU's memory (a GPU out-of-memory error says nothing of which)
        MLOG("large texture ser=%llu %ux%ux%u format %#x target %d levels %u: %llu MB%s", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels,
             (unsigned long long)(mt.allocatedSize >> 20), t->pool && nvn_sparse_pool(t->pool) ? ", in a sparse virtual pool" : t->pool && (t->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) ? ", in a virtual pool" : ""); }
    if (g_allocprof > 0) { static int n; if (n++ < 30 || n % 500 == 0) MLOG("new texture (%s) #%d ser=%llu %ux%ux%u format %#x target %d levels %u storage %p", __func__, n, (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels, (void *)t->mem); }
    if (getenv("DM_NVN_TEXCPU") && t->pool && !(t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS)) MLOG("non-swizzled texture on a CPU-visible pool ser=%llu %ux%ux%u format %#x target %d levels %u texture flags %#x pool flags %#x storage %p", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels, t->d.flags, t->pool->flags, (void *)t->mem);
    res_add(mt);
    // The takeover of the storage, the entry and the serial's publication in one hold (nvn_owner.m). A texture another thread registered under the key since the lookup above is the
    // one the storage's serials share: this one is retired
    id<MTLTexture> got = own_alias_publish(t->serial, &ak, mt);
    if (got != mt) { static int nrace; if (nrace++ < 4) MLOG("texture ser=%llu made twice over one storage: the first one registered is shared (%d so far)", (unsigned long long)t->serial, nrace); zp_take(mt); defer_obj_release(mt); }
    else if (tu) tu_register(mt, t->serial, tu_unheld);
    return tex_mtl_result(got, owned);
}
// Memory readout line: resident memory, GPU allocated, deferred-release queue, residency set object count, registered memory pools / peak / tracking table capacity, cumulative texture re-uploads.
// Purpose: pin down "crashes with no log". The system gives no notice before killing a process for memory, so only readouts left beforehand can show which number kept climbing.
// The frame hook samples every 300 frames. For the first 400 reports, a change of at least 64 MB in resident or GPU allocated memory also triggers a report. After 400 reports, log every 3000 frames.
// All integers (the frame hook runs on the guest thread's small stack, so no floating-point formatting).
static _Atomic uint64_t g_gptr_bindings, g_gptr_reads, g_gptr_added, g_gptr_bytes;   // gmem_discover: bindings with sources, readable words, newly addressed logical pool/run ranges and bytes
static _Atomic uint64_t g_ua_copies, g_ua_zero_fills, g_ua_copies_by[3];
void mtl_mem_stat(unsigned long long frame, unsigned long long rss_mb) {
    static unsigned long long last_rss, last_gpu, last_frame, last_wired; static int lines; unsigned long long gpu = (unsigned long long)(g_dev.currentAllocatedSize >> 20);
    sys_mem_t sm = sys_mem();
    unsigned long long dr = rss_mb > last_rss ? rss_mb - last_rss : last_rss - rss_mb, dg = gpu > last_gpu ? gpu - last_gpu : last_gpu - gpu, dw = sm.wired > last_wired ? sm.wired - last_wired : last_wired - sm.wired;
    // Also when the system's wired memory moved by 256 MB or a memory pressure event came (not on low free memory alone: the Mac keeps little free, which would print every time)
    static uint64_t last_ev; uint64_t ev = atomic_load(&g_mp_n[0]) + atomic_load(&g_mp_n[1]) + atomic_load(&g_mp_n[2]);
    int sparse = lines >= 400;
    if (lines && frame - last_frame < 3000 && (sparse || (dr < 64 && dg < 64 && dw < 256 && ev == last_ev))) return;
    if (!sparse) lines++;
    last_rss = rss_mb; last_gpu = gpu; last_frame = frame; last_wired = sm.wired; last_ev = ev;
    pthread_mutex_lock(&g_deferred_mu); unsigned long nd = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
    os_unfair_lock_lock(&g_res_mu); unsigned long nr = (unsigned long)(g_res_objects.count + g_tmp_res_objects.count); os_unfair_lock_unlock(&g_res_mu);
    int live = 0, peak = 0, cap = 0; nvn_dirty_stat(&live, &peak, &cap);
    os_unfair_lock_lock(&g_smu); own_stats os = own_stats_locked(); own_alias_stats as = own_alias_stats_locked(); unsigned ns = os.live, ashared = as.n, nghost = os.ghost, nwait = os.retire_wait; uint64_t ghost_puts = os.ghost_puts;
    own_alias_unheld au = own_alias_unheld_locked();   // shared textures nothing but the sharing table keeps: kept until their storage is taken over or their pool goes
    os_unfair_lock_unlock(&g_smu);
    unsigned long dead_n = 0; unsigned long long dead_mb = 0;
    // Objects read from a weak table come back retained + autoreleased: the frame hook runs on a guest thread with no autorelease pool that drains, so without this wrapper every buffer counted would be pinned for good (the readout creating the leak itself)
    int pres = 0; @autoreleasepool { os_unfair_lock_lock(&g_mu); pres = g_pool_res_n; for (id<MTLBuffer> b in g_dead_pools) { dead_n++; dead_mb += b.length; } os_unfair_lock_unlock(&g_mu); } dead_mb >>= 20;   // host objects held by serial (textures / packaged textures / programs): if it climbs along with GPU allocated, textures are not being released
    // os_proc_available_memory: how far this process is from being terminated by the system for memory, iOS only; the Mac writes "none". On a phone, a crash with no log is most likely this number reaching 0
    os_unfair_lock_lock(&g_rh_lk); unsigned rh_n = g_rh_n; uint64_t rh_bytes = g_rh_bytes; os_unfair_lock_unlock(&g_rh_lk);
    char avail[32] = "none";
#if TARGET_OS_IPHONE
    snprintf(avail, sizeof avail, "%llu MB", (unsigned long long)(os_proc_available_memory() >> 20));
#endif
    char au_detail[160] = "";
    if (au.entries) snprintf(au_detail, sizeof au_detail, " [heaps %u/%u %llu MB, sparse %u %llu MB, plain %u %llu MB, buf %u]",
                             au.heaps, au.heap_entries, (unsigned long long)(au.heap_bytes >> 20),
                             au.sparse_entries, (unsigned long long)(au.sparse_bytes >> 20),
                             au.plain_entries, (unsigned long long)(au.plain_bytes >> 20), au.buf_entries);
    char sh_detail[64] = "";
    { void nvn_shadow_stats(uint64_t *, uint64_t *); uint64_t shb = 0, shs = 0; nvn_shadow_stats(&shb, &shs);
      if (shb || shs) snprintf(sh_detail, sizeof sh_detail, ", sparse shadows %llu MB (snap %llu MB)", (unsigned long long)(shb >> 20), (unsigned long long)(shs >> 20)); }
    MLOG("memory up to frame %llu: resident %llu MB, GPU allocated %llu MB, deferred-release queue %lu, residency set %lu, serial objects %u, memory pools %d (resident %d; peak %d / tracking table capacity %d; freed but alive %lu, %llu MB), shared textures %u (%u kept by the sharing table alone, %llu MB, %llu MB of it drawn into or shader-written%s, the oldest idle %llu submissions; evicted with pools %llu (serial entries that went with them %llu), on storage takeover %llu in total), texture re-uploads %llu in total, per-frame arena blocks created %llu in total (alive %llu, %llu MB; released when idle %llu, %llu MB in total), finalized textures still referenced %u (small table, %llu put in total), retired but held by a serial %u, recycled texture heaps made %llu, reused %llu, freed %llu, waiting %u (%llu MB), shader library data %llu (%llu MB %s; failed %llu / %llu KB)%s; headroom to the system memory limit %s", frame, rss_mb, gpu, nd, nr, ns, live, pres, peak, cap, dead_n, dead_mb, ashared, au.entries, (unsigned long long)(au.bytes >> 20), (unsigned long long)(au.writable_bytes >> 20), au_detail, (unsigned long long)au.oldest_idle, (unsigned long long)as.evicted, (unsigned long long)as.pool_entries, (unsigned long long)as.taken, (unsigned long long)g_pkg_reuploads, (unsigned long long)g_arena_made, (unsigned long long)g_arena_live, (unsigned long long)(g_arena_live_bytes >> 20), (unsigned long long)g_arena_freed, (unsigned long long)(g_arena_freed_bytes >> 20), nghost, (unsigned long long)ghost_puts, nwait,
         (unsigned long long)g_rh_made, (unsigned long long)g_rh_reused, (unsigned long long)g_rh_trimmed, rh_n, (unsigned long long)(rh_bytes >> 20),
         (unsigned long long)atomic_load_explicit(&g_lib_data_n, memory_order_relaxed), (unsigned long long)(atomic_load_explicit(&g_lib_data_bytes, memory_order_relaxed) >> 20),
         atomic_load_explicit(&g_msl_img_whole_state, memory_order_relaxed) == 1 ? "sliced" : lib_borrow() ? "borrowed" : "copied",
         (unsigned long long)atomic_load_explicit(&g_lib_data_fails, memory_order_relaxed), (unsigned long long)(atomic_load_explicit(&g_lib_data_fail_bytes, memory_order_relaxed) >> 10), sh_detail, avail);
    if (sm.ok) { char pl[220], snap_s[40]; mem_pressure_said(pl, sizeof pl); snap_res_note(snap_s, sizeof snap_s);
        MLOG("system memory at frame %llu: free %llu MB, wired %llu MB, compressed %llu MB, file-backed %llu MB, purgeable %llu MB, of %llu MB; residency set %llu MB%s; %s", frame,
             (unsigned long long)sm.free, (unsigned long long)sm.wired, (unsigned long long)sm.compressed, (unsigned long long)sm.file, (unsigned long long)sm.purgeable, (unsigned long long)sm.total,
             (unsigned long long)(res_alloc_bytes_without_snapshots() >> 20), snap_s, pl); }
    { void mtl_vc_stats(unsigned *, uint64_t *, uint64_t *, uint64_t *), mtl_tb2_stats(uint64_t *, uint64_t *, uint64_t *, uint64_t *, uint64_t *); uint64_t mtl_tex_mis_count(void); unsigned vn; uint64_t vh, vm, vu, tb, tm, tf, tc, tcb;
      mtl_vc_stats(&vn, &vh, &vm, &vu); mtl_tb2_stats(&tb, &tm, &tf, &tc, &tcb);
      MLOG("texture views by Metal texture (vc_get): %u textures hold cached views; %llu views reused, %llu made in total (%llu could not be cached); texture buffers bound as 2D rows for wrapped 1D fetches %llu times, %llu made, %llu failed, %llu copied into aligned rows (%llu MB) "
           "(tbuf_as_2d); texture type mismatches no view bridges %llu in total (tex_mis_note)",
           vn, (unsigned long long)vh, (unsigned long long)vm, (unsigned long long)vu, (unsigned long long)tb, (unsigned long long)tm, (unsigned long long)tf, (unsigned long long)tc, (unsigned long long)(tcb >> 20), (unsigned long long)mtl_tex_mis_count()); }
    if (g_allocprof > 0) { char ab[256]; int o = 0; for (int i = 0; i < g_alloc_n && o < 160; i++) o += snprintf(ab + o, sizeof ab - o, " #%d %llu MB", i, (unsigned long long)(g_alloc4[i].allocatedSize >> 20));
        for (int i = 0; i < 3 && o < 245; i++) o += snprintf(ab + o, sizeof ab - o, " up%d %llu pres%d %llu", i, (unsigned long long)(g_up_alloc4[i].allocatedSize >> 20), i, (unsigned long long)(g_present_alloc4[i].allocatedSize >> 20));
        MLOG("command allocator usage:%s", ab);
        if (g_allocprof == 2 && g_cm_sub_n) { int top[6] = {-1, -1, -1, -1, -1, -1}; char cl[400]; int co = 0;
            for (int op = 0; op < 64; op++) for (int k = 0; k < 6; k++) if (top[k] < 0 || g_cm_op[op] > g_cm_op[top[k]]) { for (int j = 5; j > k; j--) top[j] = top[j - 1]; top[k] = op; break; }
            for (int k = 0; k < 6 && co < 380; k++) if (top[k] >= 0 && g_cm_op[top[k]]) co += snprintf(cl + co, sizeof cl - co, "%sop%d %llu MB over %llu ops", k ? ", " : "", top[k], (unsigned long long)(g_cm_op[top[k]] >> 20), (unsigned long long)g_cm_opn[top[k]]);
            MLOG("command memory (DM_NVN_ALLOCPROF=2, a fresh allocator per submission): %llu submissions, %llu KB on average, %llu KB at most; by operation %s",
                 (unsigned long long)g_cm_sub_n, (unsigned long long)(g_cm_sub_sum / g_cm_sub_n >> 10), (unsigned long long)(g_cm_sub_max >> 10), cl);
            MLOG("command memory by submission: under 4 MB %llu, 4-8 %llu, 8-16 %llu, 16-32 %llu, 32-64 %llu, 64-128 %llu, 128 MB or more %llu; the largest (%llu KB) began %llu encoders and %llu Metal draws",
                 (unsigned long long)g_cm_hist[0], (unsigned long long)g_cm_hist[1], (unsigned long long)g_cm_hist[2], (unsigned long long)g_cm_hist[3], (unsigned long long)g_cm_hist[4], (unsigned long long)g_cm_hist[5], (unsigned long long)g_cm_hist[6],
                 (unsigned long long)(g_cm_big_z >> 10), (unsigned long long)g_cm_big_enc, (unsigned long long)g_cm_big_draws);
            MLOG("command memory by encoder: making %llu render encoders %llu MB, inside them %llu MB; making %llu compute encoders %llu MB, inside them %llu MB; between encoders %llu MB (chunks of about 2 MB are charged to the encoder that crosses into one)",
                 (unsigned long long)g_cm_inn[2], (unsigned long long)(g_cm_in[2] >> 20), (unsigned long long)(g_cm_in[0] >> 20), (unsigned long long)g_cm_inn[3], (unsigned long long)(g_cm_in[3] >> 20),
                 (unsigned long long)(g_cm_in[1] >> 20), (unsigned long long)(g_cm_out >> 20));
            MLOG("indirect-count multi-draws: masked %llu calls encoding %llu draws (every record up to the call's maximum), counted %llu calls encoding %llu draws",
                 (unsigned long long)g_md_masked_calls, (unsigned long long)g_md_masked, (unsigned long long)g_md_counted_calls, (unsigned long long)g_md_counted); }
        MLOG("GPU allocation growth by function: pass end %llu MB, pass begin %llu MB, pipeline fetch %llu MB, argument buffers %llu MB, texture fetch %llu MB", g_ap_fn[0] >> 20, g_ap_fn[1] >> 20, g_ap_fn[2] >> 20, g_ap_fn[3] >> 20, g_ap_fn[4] >> 20); }
    if (g_allocprof > 0) { int top[4] = {-1, -1, -1, -1}; for (int o = 0; o < 64; o++) for (int k = 0; k < 4; k++) if (top[k] < 0 || g_ap_bytes[o] > g_ap_bytes[top[k]]) { for (int j = 3; j > k; j--) top[j] = top[j - 1]; top[k] = o; break; }
        MLOG("GPU allocation growth by op: op%d %llu MB, op%d %llu MB, op%d %llu MB, op%d %llu MB", top[0], g_ap_bytes[top[0]] >> 20, top[1], g_ap_bytes[top[1]] >> 20, top[2], g_ap_bytes[top[2]] >> 20, top[3], g_ap_bytes[top[3]] >> 20); }
    { void mtl_gmem_words(uint64_t *, uint64_t *, uint64_t *); uint64_t gw, go, gb; mtl_gmem_words(&gw, &go, &gb);
      if (gw) MLOG("raw pool table words at commit: %llu, of them %llu held an older table than the current one and %llu the current one behind the pools", (unsigned long long)gw, (unsigned long long)go, (unsigned long long)gb); }
    if (g_gptr_bindings) MLOG("raw pointer discovery up to frame %llu: %llu bindings, %llu pointer words read, %llu previously unaddressed ranges (%llu logical MB)", frame,
                            (unsigned long long)g_gptr_bindings, (unsigned long long)g_gptr_reads, (unsigned long long)g_gptr_added, (unsigned long long)(g_gptr_bytes >> 20));
    { uint64_t uac = atomic_load_explicit(&g_ua_copies, memory_order_relaxed);
      if (uac) MLOG("uncompressed alias copies up to frame %llu: %llu (%llu read, %llu clear-before-write, %llu bindless; %llu zero-fill)", frame,
                    (unsigned long long)uac, (unsigned long long)atomic_load_explicit(&g_ua_copies_by[0], memory_order_relaxed),
                    (unsigned long long)atomic_load_explicit(&g_ua_copies_by[1], memory_order_relaxed),
                    (unsigned long long)atomic_load_explicit(&g_ua_copies_by[2], memory_order_relaxed),
                    (unsigned long long)atomic_load_explicit(&g_ua_zero_fills, memory_order_relaxed)); }
}
static _Atomic uint64_t g_ds_cc_rel_gen, g_col_cc_rel_gen;
static void treg_retire_serial(uint64_t ser);
int mtl_tex_release(tex_t *t) {
    if (!t->serial) return 1;
    os_unfair_lock_lock(&g_smu);
    int was_live = own_tex_end_locked(t);   // -1: a copy's Finalize, the texture's own object still holds it (nvn_owner.m)
    if (was_live < 0) { os_unfair_lock_unlock(&g_smu); return 0; }
    if (was_live) {
        if (fmt_depth(t->d.format)) atomic_fetch_add_explicit(&g_ds_cc_rel_gen, 1, memory_order_release);
        else atomic_fetch_add_explicit(&g_col_cc_rel_gen, 1, memory_order_release);
    }
    // A live texture resolved via g_by_serial leaves g_alias_seen stuck at its creation frame; refresh it here so a texture
    // finalized after >= ALIAS_IDLE frames still gets its ALIAS_IDLE grace window instead of immediate eviction on the same frame.
    if (was_live) {
        alias_key ak = tex_alias_key(t);   // uses t->pool pointer value only (never dereferences t->pool)
        own_alias_touch_serial_locked(t->serial, &ak, srgb_twins(ak.d.format));
    }
    image_desc_del_locked(t->serial);
    os_unfair_lock_lock(&g_cpu_tex_mu);
    cpu_pool *cp = cpu_pool_get(t->pool, 0);
    if (cp) {
        void *pool = nvn_hm_del(&cp->live, &t->serial);
        if (pool) {
            g_cpu_tex_n--;
            if (t->pool && t->mem) nvn_hm_put(&cp->retired, &t->serial, pool);
        }
    }
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    os_unfair_lock_unlock(&g_smu);
    vtex_del(t->serial);   // do not dereference t->pool: a game may finalize a texture after its pool was freed
    tex_serial_del(t->serial);
    // Only the first release of a serial retires its descriptors. NVNtexture is plain data: Breath of the Wild copies texture objects and finalizes each copy
    // (about 100 a frame), so the same serial came back here again and again while its descriptor list grew (5,900 IDs registered with one serial); each walk
    // found them all retired already, and the walks took about as much of the game thread as the game. Descriptors registered after the first release are
    // retired at registration (mtl_reg_tex), so there is nothing left for a later walk to do
    if (was_live) { movie_tex_retire(t); treg_retire_serial(t->serial); }
    return 1;
}
