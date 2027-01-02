// NVN2 AS storage is opaque. Its guest buffer address names a Metal AS; triangle
// and instance data remain ordinary GPU buffers and are consumed in command order.
// Included after dispatch_enc: all work stays on the existing Metal4 queue.
// Metal's ordinary query returns IDs/transforms, but not the original instance
// SBT contribution. Retain only that GPU-consumed word, not a second AS model.
enum { AS_SBT_POOL_MAX = 8 };
static struct { __strong id<MTLBuffer> buf; uint64_t fence; } g_as_sbt_pool[AS_SBT_POOL_MAX];
static int g_as_sbt_pool_n;
static os_unfair_lock g_as_sbt_mu = OS_UNFAIR_LOCK_INIT;
static id<MTLBuffer> as_sbt_alloc(size_t bytes) {
    size_t need = 4096u;
    while (need < bytes && need < (SIZE_MAX >> 1)) need <<= 1;
    if (need < bytes) need = (bytes + 4095u) & ~(size_t)4095u;
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    id<MTLBuffer> hit = nil;
    os_unfair_lock_lock(&g_as_sbt_mu);
    for (int i = 0; i < g_as_sbt_pool_n; i++) {
        id<MTLBuffer> b = g_as_sbt_pool[i].buf;
        if (g_as_sbt_pool[i].fence <= done && b.length >= need && b.length <= need * 2u) {
            hit = b;
            for (int j = i + 1; j < g_as_sbt_pool_n; j++) g_as_sbt_pool[j - 1] = g_as_sbt_pool[j];
            g_as_sbt_pool[--g_as_sbt_pool_n].buf = nil;
            break;
        }
    }
    os_unfair_lock_unlock(&g_as_sbt_mu);
    if (hit) return hit;
    id<MTLBuffer> b = [g_dev newBufferWithLength:need options:MTLResourceStorageModeShared];
    if (!b) MDIE("[RED] AS SBT snapshot allocation failed");
    b.label = @"AS SBT snapshot";
    res_add(b);
    return b;
}
static void as_sbt_recycle(id<MTLBuffer> b, uint64_t fence) {
    if (!b) return;
    id<MTLBuffer> evict = nil;
    uint64_t evict_fence = 0;
    os_unfair_lock_lock(&g_as_sbt_mu);
    if (g_as_sbt_pool_n == AS_SBT_POOL_MAX) {
        evict = g_as_sbt_pool[0].buf;
        evict_fence = g_as_sbt_pool[0].fence;
        for (int j = 1; j < g_as_sbt_pool_n; j++) g_as_sbt_pool[j - 1] = g_as_sbt_pool[j];
        g_as_sbt_pool_n--;
    }
    g_as_sbt_pool[g_as_sbt_pool_n].buf = b;
    g_as_sbt_pool[g_as_sbt_pool_n].fence = fence;
    g_as_sbt_pool_n++;
    os_unfair_lock_unlock(&g_as_sbt_mu);
    if (evict) defer_obj_at(evict, 0, evict_fence);
}
@interface NvAsSbt : NSObject
@property id<MTLBuffer> buffer;
@property uint64_t fence;
@property uint32_t count;
@end
@implementation NvAsSbt
- (void)dealloc { if(_buffer)as_sbt_recycle(_buffer,_fence); }
@end
@interface NvAccel : NSObject
@property id<MTLAccelerationStructure> object;
@property NSArray<NvAccel *> *children;
@property NvAsSbt *sbt;
@property id<MTLBuffer> compactSize;
@property uint64_t compactFence;
@property uint64_t guestSize;
@property uint64_t guestMetaSize;
@property const void *pool;
@property uint32_t flags;
@property BOOL instances;
@end
@implementation NvAccel
- (void)dealloc {
    // A TLAS retains its children. Removing a guest address must not retire a
    // BLAS that a live TLAS still references, including after compaction.
    uint64_t open=atomic_load(&g_sub_open),fence=open?open:atomic_load(&g_fence);
    if(_object)defer_obj_at(_object,0,fence);
    if(_compactSize)defer_obj_at(_compactSize,0,fence);
}
@end
@interface NvAsCopy : NSObject
@property NvAccel *source;
@property const void *pool;
@property uint64_t guestSize;
@end
@implementation NvAsCopy
@end
// A buffer is a view of pool bytes, so its Initialize/Finalize cannot prove the
// opaque contents dead. Keep address identities until an overlapping AS write or
// pool retirement. This conservatively retains freed suballocations in a pool
// whose allocator gives no content-lifetime notification.
// g_as_copied tracks raw buffer-to-buffer copies of built AS storage so a
// subsequent nvnCommandBufferRelocateAccelerationStructure(cmdBuf, dst) can
// materialize the relocated Metal AS at dst even if src was overwritten.
// Entries track the destination pool for retirement and detach copy-on-write
// if the source NvAccel is later mutated in place before relocation.
static NSMutableDictionary<NSNumber *, NvAccel *> *g_as;
static NSMutableDictionary<NSNumber *, NvAsCopy *> *g_as_copied;
static pthread_mutex_t g_as_mu = PTHREAD_MUTEX_INITIALIZER;

static NvAccel *as_find(uint64_t address) {
    pthread_mutex_lock(&g_as_mu); NvAccel *a = g_as[@(address)]; pthread_mutex_unlock(&g_as_mu);
    return a;
}
static void as_note_b2b(uint64_t src, uint64_t dst, uint64_t size) {
    if (!size || src == dst) return;
    uint64_t src_end = src <= UINT64_MAX - size ? src + size : UINT64_MAX;
    uint64_t dst_end = dst <= UINT64_MAX - size ? dst + size : UINT64_MAX;
    int interesting = 0;
    pthread_mutex_lock(&g_as_mu);
    if (g_as.count || g_as_copied.count) {
        NvAccel *exact = g_as[@(src)] ?: g_as_copied[@(src)].source;
        if (exact && exact.guestSize <= size) interesting = 1;
        if (!interesting) {
            for (NSNumber *k in g_as) {
                uint64_t addr = k.unsignedLongLongValue;
                if (addr >= src && addr < src_end && g_as[k].guestSize <= src_end - addr) { interesting = 1; break; }
            }
        }
        if (!interesting) {
            for (NSNumber *k in g_as_copied) {
                uint64_t addr = k.unsignedLongLongValue;
                NvAsCopy *c = g_as_copied[k];
                if ((addr >= src && addr < src_end && c.guestSize <= src_end - addr) ||
                    (addr < dst_end && dst < addr + c.guestSize)) {
                    interesting = 1; break;
                }
            }
        }
    }
    pthread_mutex_unlock(&g_as_mu);
    if (!interesting) return;

    // Acquire g_mu before g_as_mu (same lock order as as_new / as_drop_pool)
    // so destination pool lookup is atomic with pool retirement.
    NSMutableArray *gone = [NSMutableArray array];
    os_unfair_lock_lock(&g_mu);
    int pi = pool_find(dst, 1);
    const void *dst_pool = pi >= 0 ? g_pools[pi].key : NULL;
    pthread_mutex_lock(&g_as_mu);
    NSMutableArray<NSNumber *> *dst_keys = nil;
    NSMutableArray<NvAccel *> *sources = nil;
    if (dst_pool) {
        for (NSNumber *k in g_as) {
            uint64_t addr = k.unsignedLongLongValue;
            NvAccel *v = g_as[k];
            if (addr >= src && addr < src_end && v.guestSize <= src_end - addr) {
                uint64_t off = addr - src;
                if (dst <= UINT64_MAX - off) {
                    if (!dst_keys) { dst_keys = [NSMutableArray array]; sources = [NSMutableArray array]; }
                    [dst_keys addObject:@(dst + off)];
                    [sources addObject:v];
                }
            }
        }
        for (NSNumber *k in g_as_copied) {
            uint64_t addr = k.unsignedLongLongValue;
            NvAsCopy *c = g_as_copied[k];
            if (addr >= src && addr < src_end && c.guestSize <= src_end - addr && !g_as[k]) {
                uint64_t off = addr - src;
                if (dst <= UINT64_MAX - off) {
                    if (!dst_keys) { dst_keys = [NSMutableArray array]; sources = [NSMutableArray array]; }
                    [dst_keys addObject:@(dst + off)];
                    [sources addObject:c.source];
                }
            }
        }
    }
    for (NSNumber *k in g_as_copied.allKeys) {
        uint64_t addr = k.unsignedLongLongValue;
        NvAsCopy *old = g_as_copied[k];
        if (addr < dst_end && dst < addr + old.guestSize) {
            [gone addObject:old];
            [g_as_copied removeObjectForKey:k];
        }
    }
    for (NSUInteger i = 0; i < dst_keys.count; i++) {
        uint64_t daddr = dst_keys[i].unsignedLongLongValue;
        NvAccel *s = sources[i];
        if (s.guestSize > UINT64_MAX - daddr) continue;
        NvAsCopy *entry = [NvAsCopy new];
        entry.source = s;
        entry.pool = dst_pool;
        entry.guestSize = s.guestSize;
        if (!g_as_copied) g_as_copied = [NSMutableDictionary dictionary];
        if (g_as_copied[dst_keys[i]]) [gone addObject:g_as_copied[dst_keys[i]]];
        g_as_copied[dst_keys[i]] = entry;
    }
    pthread_mutex_unlock(&g_as_mu);
    os_unfair_lock_unlock(&g_mu);
}
uint64_t mtl_as_resource_id(uint64_t address) {
    NvAccel *a = as_find(address);
    if (!a) MDIE("[RED] acceleration structure %#llx has not been built", (unsigned long long)address);
    return a.object.gpuResourceID._impl;
}
uint64_t mtl_as_bound_address(unsigned stage, unsigned slot) { return stage < 9 && slot < 32 ? S.acceleration[stage][slot] : 0; }
// The built top-level structure whose address the n bytes at words hold (8-byte aligned), 0 for none; *found counts the different ones across calls
static uint64_t as_tlas_in(const uint64_t *words, size_t n, uint64_t root, int *found) {
    pthread_mutex_lock(&g_as_mu);
    for (NSNumber *key in g_as) {
        uint64_t address = key.unsignedLongLongValue;
        if (!g_as[key].instances || address == root) continue;
        for (size_t i = 0; i < n / 8; i++) if (words[i] == address) { root = address; ++*found; break; }
    }
    pthread_mutex_unlock(&g_as_mu);
    return root;
}
int mtl_as_acquire(uint64_t address,nvn_as_binding *binding) {
    if(!binding)MDIE("[RED] AS dispatch binding output is null");
    memset(binding,0,sizeof *binding);if(!address)return 0;
    uint64_t fence=atomic_load(&g_sub_open);
    if(!fence)MDIE("[RED] AS dispatch bindings require an open GPU submission");
    NvAccel *a=as_find(address);if(!a)MDIE("[RED] acceleration structure %#llx has not been built",(unsigned long long)address);
    NvAsSbt *sbt=a.sbt;if(sbt)sbt.fence=MAX(sbt.fence,fence);
    *binding=(nvn_as_binding){a.object.gpuResourceID._impl,sbt.buffer.gpuAddress,sbt.count,
                              a.instances?NVN_AS_BINDING_TLAS:NVN_AS_BINDING_BLAS};
    // NvAccel's destructor already fence-retires the AS/children. Pin its owner
    // explicitly for the dispatch, and the selected SBT owner separately: an
    // in-place rebuild can replace a.sbt before deferred encoding/GPU execution.
    defer_obj_at(sbt?@[a,sbt]:@[a],1,fence);return 1;
}
static void as_drop_pool(const void *pool) {   // g_mu held: cannot race a new AS registry entry
    NSMutableArray *gone = [NSMutableArray array];
    pthread_mutex_lock(&g_as_mu);
    for (NSNumber *key in g_as.allKeys) if (g_as[key].pool == pool) { [gone addObject:g_as[key]]; [g_as removeObjectForKey:key]; }
    for (NSNumber *key in g_as_copied.allKeys) if (g_as_copied[key].pool == pool) { [gone addObject:g_as_copied[key]]; [g_as_copied removeObjectForKey:key]; }
    pthread_mutex_unlock(&g_as_mu);
}
// Metal 4 AS descriptors and MTL4ComputeCommandEncoder AS operations require
// MTLGPUFamilyApple9 (M3 / A17 Pro+); Apple7/Apple8 GPUs (M1/M2, A14–A16) use
// software BVH emulation and leave MTL4 AS encoder methods as no-ops while
// supporting Metal 3 MTLAccelerationStructureCommandEncoder on the classic queue.
static int g_as_mtl3_force;   // test hook (t_nvn_accel): forces the pre-Apple9 Metal 3 AS path; the host never sets it
static int as_use_mtl3(void) { return g_as_mtl3_force || ![g_dev supportsFamily:MTLGPUFamilyApple9]; }

typedef struct { id<MTLBuffer> buffer; uint64_t offset, gpu, length; } as_buf;
static as_buf as_buf_range(uint64_t address, uint64_t length) {
    void *buffer; uint64_t offset, gpu;
    if (!address || !length || length > UINT64_MAX - address || !mtl_gpu_addr(address, length, &buffer, &offset, &gpu))
        MDIE("[RED] acceleration-structure buffer %#llx + %#llx is outside a memory pool", (unsigned long long)address, (unsigned long long)length);
    return (as_buf){(__bridge id<MTLBuffer>)buffer, offset, gpu, length};
}
static void as_storage(uint64_t address, uint64_t length) {
    if (!address || !length || length > UINT64_MAX-address) MDIE("[RED] invalid acceleration-structure storage range");
    if(address&255)MDIE("[RED] acceleration-structure storage %#llx is not 256-byte aligned",(unsigned long long)address);
    if (nvn_sparse_alias(address, address + length)) MDIE("[RED] sparse acceleration-structure storage is not implemented");
    (void)as_buf_range(address, length);
}
static void as_validate(const nvn_as_build *b) {
    if (!b || (b->count && !b->geometries) || b->operation > 1) MDIE("[RED] invalid NVN2 acceleration-structure build descriptor");
    if (b->flags & ~0x3fu) MDIE("[RED] acceleration-structure build flags %#x are not implemented", b->flags);
}
static MTLAttributeFormat as_format(unsigned f, unsigned *bytes) {
    switch (f) {
        case NVN_FORMAT_RG32F: *bytes=8; return MTLAttributeFormatFloat2;
        case NVN_FORMAT_RGB32F: *bytes=12; return MTLAttributeFormatFloat3;
        case NVN_FORMAT_RGBX32F: case NVN_FORMAT_RGBA32F: *bytes=16; return MTLAttributeFormatFloat3;
        case NVN_FORMAT_RG16F: *bytes=4; return MTLAttributeFormatHalf2;
        case NVN_FORMAT_RGB16F: *bytes=6; return MTLAttributeFormatHalf3;
        case NVN_FORMAT_RGBA16F: *bytes=8; return MTLAttributeFormatHalf3;
        case NVN_FORMAT_RG16: *bytes=4; return MTLAttributeFormatUShort2Normalized;
        case NVN_FORMAT_RGB16: *bytes=6; return MTLAttributeFormatUShort3Normalized;
        case NVN_FORMAT_RGBA16: *bytes=8; return MTLAttributeFormatUShort3Normalized;
        case NVN_FORMAT_RG16SN: *bytes=4; return MTLAttributeFormatShort2Normalized;
        case NVN_FORMAT_RGB16SN: *bytes=6; return MTLAttributeFormatShort3Normalized;
        case NVN_FORMAT_RGBA16SN: *bytes=8; return MTLAttributeFormatShort3Normalized;
        case NVN_FORMAT_RGB10A2: *bytes=4; return MTLAttributeFormatUInt1010102Normalized;
        case NVN_FORMAT_RGB10A2SN: *bytes=4; return MTLAttributeFormatInt1010102Normalized;
        default: MDIE("[RED] acceleration-structure vertex format %#x is not implemented", f);
    }
}
static unsigned as_format_code(unsigned f) {
    switch (f) {
        case NVN_FORMAT_RG32F: return 0;
        case NVN_FORMAT_RGB32F: case NVN_FORMAT_RGBX32F: case NVN_FORMAT_RGBA32F: return 1;
        case NVN_FORMAT_RG16F: return 2;
        case NVN_FORMAT_RGB16F: case NVN_FORMAT_RGBA16F: return 3;
        case NVN_FORMAT_RG16: return 4;
        case NVN_FORMAT_RGB16: case NVN_FORMAT_RGBA16: return 5;
        case NVN_FORMAT_RG16SN: return 6;
        case NVN_FORMAT_RGB16SN: case NVN_FORMAT_RGBA16SN: return 7;
        case NVN_FORMAT_RGB10A2: return 8;
        case NVN_FORMAT_RGB10A2SN: return 9;
        default: MDIE("[RED] acceleration-structure vertex format %#x is not implemented", f);
    }
}
static uint64_t as_meta_layout(const nvn_as_build *b, uint64_t *tri_idx_off, uint64_t *tri_blocks_off) {
    if (tri_idx_off) *tri_idx_off = 0;
    if (tri_blocks_off) *tri_blocks_off = 0;
    if (b->count && b->geometries[0].type == 3) {
        uint64_t count = b->geometries[0].instances.count;
        return (0x180ull + count * 128ull + 255ull) & ~255ull;
    }
    uint64_t total_tris = 0;
    for (unsigned i = 0; i < b->count; i++) {
        const nvn_as_geometry *g = &b->geometries[i];
        if (g->type != 1) continue;
        const typeof(g->triangles) *t = &g->triangles;
        uint64_t cnt = t->index_count ? t->index_count : t->vertex_count;
        total_tris += cnt / 3ull;
    }
    if (!total_tris) return 0;
    uint64_t idx_off = (0x100ull + (uint64_t)b->count * 16ull + 15ull) & ~15ull;
    uint64_t blk_off = (idx_off + total_tris * 4ull + 127ull) & ~127ull;
    uint64_t blocks = (total_tris + 2ull) / 3ull;
    if (tri_idx_off) *tri_idx_off = idx_off;
    if (tri_blocks_off) *tri_blocks_off = blk_off;
    return (blk_off + blocks * 128ull + 255ull) & ~255ull;
}
static id<MTLComputePipelineState> as_kernel(int kind) {
    static id<MTLComputePipelineState> ps[4];
    static NSString *const names[4] = {@"indices8", @"instances", @"bake_triangles", @"clamp_u64"};
    if (!ps[kind]) { NSError *e=nil; id<MTLLibrary> lib=host_lib_from(g_comp4,"accel",&e); id<MTLFunction> f=[lib newFunctionWithName:names[kind]];
        ps[kind]=f?dev_cps(f, &e):nil;
        if(!ps[kind]) MDIE("[RED] acceleration-structure conversion pipeline: %s", e.localizedDescription.UTF8String);
    }
    return ps[kind];
}
static void as_clamp_compact(NvAccel *a) {
    if (!a.compactSize || !a.guestMetaSize) return;
    id<MTLBuffer> lo; size_t loo = arena_alloc(8, &lo);
    uint64_t min_sz = a.guestMetaSize;
    memcpy((uint8_t *)lo.contents + loo, &min_sz, 8);
    id<MTL4ComputeCommandEncoder> e = dispatch_enc();
    enc_c_pso(e, as_kernel(3));
    enc_c_args(e, a.compactSize.gpuAddress, 0);
    enc_c_args(e, lo.gpuAddress + loo, 1);
    enc_c_dispatch(e, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
    as_barrier();
}
static void as_bake_blas(const nvn_as_build *b, uint64_t meta_size, uint64_t tri_idx_off, uint64_t tri_blocks_off) {
    if (!meta_size) return;
    as_buf dst = as_buf_range(b->destination, meta_size);
    size_t hdr_bytes = (size_t)(0x100ull + (uint64_t)b->count * 16ull);
    id<MTLBuffer> hdr; size_t ho = arena_alloc(hdr_bytes, &hdr);
    uint8_t *hp = (uint8_t *)hdr.contents + ho;
    memset(hp, 0, hdr_bytes);
    uint64_t geom_off = 0x100ull;
    memcpy(hp + 0x10, &tri_blocks_off, 8);
    memcpy(hp + 0xb0, &geom_off, 8);
    memcpy(hp + 0xb8, &tri_idx_off, 8);
    uint32_t prim_base = 0;
    for (unsigned i = 0; i < b->count; i++) {
        memcpy(hp + 0x100 + (size_t)i * 16, &prim_base, 4);
        const nvn_as_geometry *g = &b->geometries[i];
        if (g->type != 1) continue;
        const typeof(g->triangles) *t = &g->triangles;
        prim_base += (uint32_t)((t->index_count ? t->index_count : t->vertex_count) / 3u);
    }
    id<MTL4ComputeCommandEncoder> ce = dispatch_enc();
    [ce copyFromBuffer:hdr sourceOffset:ho toBuffer:dst.buffer destinationOffset:dst.offset size:hdr_bytes];
    blit_barrier();
    prim_base = 0;
    for (unsigned i = 0; i < b->count; i++) {
        const nvn_as_geometry *g = &b->geometries[i];
        if (g->type != 1) continue;
        const typeof(g->triangles) *t = &g->triangles;
        uint32_t tris = (uint32_t)((t->index_count ? t->index_count : t->vertex_count) / 3u);
        if (!tris) continue;
        unsigned vbytes; (void)as_format(t->vertex_format, &vbytes);
        uint32_t vstride = (uint32_t)(t->vertex_stride ? t->vertex_stride : vbytes);
        as_buf vr = as_buf_range(t->vertices, (uint64_t)t->vertex_count * vstride);
        uint32_t idx_type = 0;
        uint64_t ir_gpu = vr.gpu;
        if (t->index_count) {
            as_buf ir = as_buf_range(t->indices, (uint64_t)t->index_count * (1ull << t->index_type));
            ir_gpu = ir.gpu;
            idx_type = t->index_type == 0 ? 3u : (uint32_t)t->index_type;
        }
        uint64_t tr_gpu = t->transform ? as_buf_range(t->transform, 48).gpu : vr.gpu;
        uint32_t params[8] = {tris, prim_base, vstride, as_format_code(t->vertex_format), idx_type, t->transform ? 1u : 0u, (uint32_t)tri_idx_off, (uint32_t)tri_blocks_off};
        id<MTLBuffer> pb; size_t po = arena_alloc(sizeof params, &pb);
        memcpy((uint8_t *)pb.contents + po, params, sizeof params);
        ce = dispatch_enc();
        enc_c_pso(ce, as_kernel(2));
        enc_c_args(ce, vr.gpu, 0); enc_c_args(ce, ir_gpu, 1); enc_c_args(ce, tr_gpu, 2);
        enc_c_args(ce, dst.gpu, 3); enc_c_args(ce, pb.gpuAddress + po, 4);
        enc_c_dispatch(ce, MTLSizeMake((tris + 63u) / 64u, 1, 1), MTLSizeMake(64, 1, 1));
        prim_base += tris;
    }
    blit_barrier();
    sbw_note(b->destination, meta_size, SBW_GPU);
}
static void as_barrier(void) {
    // AS work has its own Metal stage on Metal 4. On pre-Apple9 GPUs, AS work runs on
    // the classic queue ordered by MTLSharedEvent; omit MTLStageAccelerationStructure there.
    MTLStages stages=MTLStageDispatch|MTLStageBlit|(as_use_mtl3()?0:MTLStageAccelerationStructure);
    [g_blit barrierAfterEncoderStages:stages beforeEncoderStages:stages visibilityOptions:blit_vis()];
    g_bw_n=g_br_n=g_dw_n=g_dr_n=g_blit_ops=0;g_blit_barriers++;
}
static MTLAccelerationStructureDescriptor *as_descriptor(const nvn_as_build *b, int execute, uint64_t guest_tlas_gpu, NSArray<NvAccel *> **children, NvAsSbt **sbt) {
    as_validate(b);
    int mtl3 = as_use_mtl3();
    MTLAccelerationStructureUsage usage = b->flags & NVN_AS_ALLOW_UPDATE ? MTLAccelerationStructureUsageRefit : 0;
    if (b->count && b->geometries[0].type == 3) {
        if (b->count != 1) MDIE("[RED] multiple instance geometries in an acceleration structure are not implemented");
        const nvn_as_geometry *g=b->geometries;
        NSUInteger count=g->instances.count, stride=sizeof(MTLIndirectAccelerationStructureInstanceDescriptor);
        id<MTLBuffer> out=nil; size_t oo=0;
        if(execute && count) {
            // Instance addresses can be GPU-written. Retain the complete lookup
            // set without a CPU readback; retiring a registry entry must not free
            // a child a built TLAS might reference. This can overretain children.
            NSMutableArray<NvAccel *> *keep=[NSMutableArray array]; NSMutableArray<NSNumber *> *keys=[NSMutableArray array];
            pthread_mutex_lock(&g_as_mu);
            for(NSNumber *key in g_as) if(!g_as[key].instances) [keys addObject:key];
            [keys sortUsingSelector:@selector(compare:)];
            id<MTLBuffer> map; size_t mo=arena_alloc(MAX((size_t)16,keys.count*16),&map); uint64_t *pairs=(uint64_t *)((uint8_t *)map.contents+mo);
            for(NSUInteger i=0;i<keys.count;i++) { NvAccel *a=g_as[keys[i]]; pairs[2*i]=keys[i].unsignedLongLongValue; pairs[2*i+1]=a.object.gpuResourceID._impl; [keep addObject:a]; }
            pthread_mutex_unlock(&g_as_mu);
            if(!keys.count)MDIE("[RED] nonempty AS instance input has no built child acceleration structures");
            if(children)*children=keep;
            NvAsSbt *snapshot=[NvAsSbt new];snapshot.count=(uint32_t)count;snapshot.fence=atomic_load(&g_sub_open);
            snapshot.buffer=as_sbt_alloc(count*sizeof(uint32_t));
            *sbt=snapshot;
            as_buf src=as_buf_range(g->instances.address,count*64);
            id<MTLBuffer> params,status; oo=arena_alloc(count*stride,&out); size_t po=arena_alloc(8,&params),so=arena_alloc(16,&status);
            memset((uint8_t *)status.contents+so,0,16);
            [g_commit_blocks addObject:^{
                const uint32_t *v=(const uint32_t *)((const uint8_t *)status.contents+so);
                if(v[0]==1)MDIE("[RED] AS instance %u references an unbuilt child address %#llx",v[1],(unsigned long long)((uint64_t)v[2]|(uint64_t)v[3]<<32));
                if(v[0]==2)MDIE("[RED] AS instance %u has unsupported option bits %#x",v[1],v[2]);
            }];
            uint32_t n[2]={(uint32_t)count,(uint32_t)keys.count};memcpy((uint8_t *)params.contents+po,n,8);
            id<MTL4ComputeCommandEncoder> e=dispatch_enc();
            enc_c_pso(e,as_kernel(1));enc_c_args(e,src.gpu,0);enc_c_args(e,out.gpuAddress+oo,1);enc_c_args(e,map.gpuAddress+mo,2);enc_c_args(e,params.gpuAddress+po,3);enc_c_args(e,status.gpuAddress+so,4);enc_c_args(e,snapshot.buffer.gpuAddress,5);enc_c_args(e,guest_tlas_gpu,6);
            enc_c_dispatch(e,MTLSizeMake((count+63)/64,1,1),MTLSizeMake(64,1,1));
            blit_barrier();
        }
        if(execute && !out) oo=arena_alloc(stride,&out);   // Metal 3/4 validation rejects a nil or zero-length instanceDescriptorBuffer even when instanceCount == 0
        if(mtl3) {
            MTLInstanceAccelerationStructureDescriptor *d=[MTLInstanceAccelerationStructureDescriptor descriptor];
            d.usage=usage; d.instanceCount=count; d.instanceDescriptorType=MTLAccelerationStructureInstanceDescriptorTypeIndirect;
            d.instanceDescriptorStride=stride; d.instanceTransformationMatrixLayout=MTLMatrixLayoutRowMajor;
            if(out) { d.instanceDescriptorBuffer=out; d.instanceDescriptorBufferOffset=oo; }
            return d;
        }
        MTL4InstanceAccelerationStructureDescriptor *d=[MTL4InstanceAccelerationStructureDescriptor new];
        d.usage=usage; d.instanceCount=count; d.instanceDescriptorStride=stride;
        d.instanceTransformationMatrixLayout=MTLMatrixLayoutRowMajor;
        d.instanceDescriptorBuffer=(MTL4BufferRange){out?out.gpuAddress+oo:0,out?MAX(count,(NSUInteger)1)*stride:0};
        return d;
    }
    NSMutableArray *geometries=[NSMutableArray array];
    for(unsigned i=0;i<b->count;i++) {
        const nvn_as_geometry *g=&b->geometries[i];
        if(g->type==1) {
            const typeof(g->triangles) *t=&g->triangles;
            if(t->primitive_offset) MDIE("[RED] nonzero NVN2 triangle primitive offset is not implemented (offset %#x)",t->primitive_offset);
            if(t->transform & 3) MDIE("[RED] AS triangle transform address %#llx is not 4-byte aligned",(unsigned long long)t->transform);
            if(t->flags & ~3u) MDIE("[RED] triangle flags %#x are not implemented",t->flags);
            unsigned bytes; MTLAttributeFormat vfmt=as_format(t->vertex_format,&bytes);
            NSUInteger vstride=t->vertex_stride?t->vertex_stride:bytes;
            if(vstride<bytes)MDIE("[RED] AS vertex stride %lu is smaller than its %u-byte format",(unsigned long)vstride,bytes);
            if((t->index_count?t->index_count:t->vertex_count)%3)MDIE("[RED] AS triangle input count is not a multiple of three");
            if(t->index_count && !t->vertex_count)MDIE("[RED] indexed AS geometry has no vertices");
            NSUInteger tris=(t->index_count?t->index_count:t->vertex_count)/3;
            BOOL opaque=!!(t->flags&1), allowDup=!(t->flags&2);
            uint64_t vbytes=(uint64_t)t->vertex_count*vstride;
            as_buf vr={nil,0,0,vbytes}; if(execute && vbytes) vr=as_buf_range(t->vertices,vbytes);
            as_buf tr={nil,0,0,t->transform?48:0}; if(execute && t->transform) tr=as_buf_range(t->transform,48);
            as_buf ir={nil,0,0,0}; MTLIndexType itype=MTLIndexTypeUInt16;
            if(t->index_count) {
                if(t->index_type>2) MDIE("[RED] invalid AS index type %u",t->index_type);
                itype=t->index_type==2?MTLIndexTypeUInt32:MTLIndexTypeUInt16;
                ir.length=(uint64_t)t->index_count*(t->index_type==2?4:2);
                if(execute) {
                    as_buf input=as_buf_range(t->indices,(uint64_t)t->index_count*(1u<<t->index_type));
                    if(t->index_type) ir=input;
                    else { id<MTLBuffer> out,params;size_t oo=arena_alloc((size_t)t->index_count*2,&out),po=arena_alloc(4,&params);memcpy((uint8_t *)params.contents+po,&t->index_count,4);
                        id<MTL4ComputeCommandEncoder> e=dispatch_enc();enc_c_pso(e,as_kernel(0));enc_c_args(e,input.gpu,0);enc_c_args(e,out.gpuAddress+oo,1);enc_c_args(e,params.gpuAddress+po,2);
                        enc_c_dispatch(e,MTLSizeMake((t->index_count+63)/64,1,1),MTLSizeMake(64,1,1));blit_barrier();
                        ir=(as_buf){out,oo,out.gpuAddress+oo,(uint64_t)t->index_count*2}; }
                }
            }
            if(mtl3) {
                MTLAccelerationStructureTriangleGeometryDescriptor *d=[MTLAccelerationStructureTriangleGeometryDescriptor descriptor];
                d.vertexFormat=vfmt; d.vertexStride=vstride; d.triangleCount=tris; d.opaque=opaque; d.allowDuplicateIntersectionFunctionInvocation=allowDup;
                if(vr.buffer) { d.vertexBuffer=vr.buffer; d.vertexBufferOffset=vr.offset; }
                if(tr.buffer) { d.transformationMatrixBuffer=tr.buffer; d.transformationMatrixBufferOffset=tr.offset; d.transformationMatrixLayout=MTLMatrixLayoutRowMajor; }
                if(t->index_count) { d.indexType=itype; if(ir.buffer) { d.indexBuffer=ir.buffer; d.indexBufferOffset=ir.offset; } }
                [geometries addObject:d];
            } else {
                MTL4AccelerationStructureTriangleGeometryDescriptor *d=[MTL4AccelerationStructureTriangleGeometryDescriptor new];
                d.vertexFormat=vfmt; d.vertexStride=vstride; d.triangleCount=tris; d.opaque=opaque; d.allowDuplicateIntersectionFunctionInvocation=allowDup;
                d.vertexBuffer=(MTL4BufferRange){vr.gpu,vr.length};
                if(tr.gpu) { d.transformationMatrixBuffer=(MTL4BufferRange){tr.gpu,tr.length}; d.transformationMatrixLayout=MTLMatrixLayoutRowMajor; }
                if(t->index_count) { d.indexType=itype; d.indexBuffer=(MTL4BufferRange){ir.gpu,ir.length}; }
                [geometries addObject:d];
            }
        } else if(g->type==2) {
            if(g->aabbs.flags&~3u)MDIE("[RED] bounding-box flags %#x are not implemented",g->aabbs.flags);
            NSUInteger bcount=g->aabbs.count, bstride=g->aabbs.stride?g->aabbs.stride:24;
            BOOL opaque=!!(g->aabbs.flags&1), allowDup=!(g->aabbs.flags&2);
            if(bstride<24 || bstride%4)MDIE("[RED] invalid AS bounding-box stride %lu",(unsigned long)bstride);
            as_buf br={nil,0,0,bcount*bstride};
            if(execute && bcount) br=as_buf_range(g->aabbs.boxes,br.length);
            if(mtl3) {
                MTLAccelerationStructureBoundingBoxGeometryDescriptor *d=[MTLAccelerationStructureBoundingBoxGeometryDescriptor descriptor];
                d.boundingBoxCount=bcount; d.boundingBoxStride=bstride; d.opaque=opaque; d.allowDuplicateIntersectionFunctionInvocation=allowDup;
                if(br.buffer) { d.boundingBoxBuffer=br.buffer; d.boundingBoxBufferOffset=br.offset; }
                [geometries addObject:d];
            } else {
                MTL4AccelerationStructureBoundingBoxGeometryDescriptor *d=[MTL4AccelerationStructureBoundingBoxGeometryDescriptor new];
                d.boundingBoxCount=bcount; d.boundingBoxStride=bstride; d.opaque=opaque; d.allowDuplicateIntersectionFunctionInvocation=allowDup;
                d.boundingBoxBuffer=(MTL4BufferRange){br.gpu,br.length};
                [geometries addObject:d];
            }
        } else MDIE("[RED] NVN2 acceleration geometry kind %u is not implemented",g->type);
    }
    if(mtl3) { MTLPrimitiveAccelerationStructureDescriptor *d=[MTLPrimitiveAccelerationStructureDescriptor descriptor]; d.usage=usage; d.geometryDescriptors=geometries; return d; }
    MTL4PrimitiveAccelerationStructureDescriptor *d=[MTL4PrimitiveAccelerationStructureDescriptor new]; d.usage=usage; d.geometryDescriptors=geometries; return d;
}
void mtl_as_sizes(const nvn_as_build *b,uint64_t *storage,uint64_t *scratch,uint64_t *update) { @autoreleasepool {
    mtl_init(); if(!g_dev.supportsRaytracing)MDIE("[RED] this Metal device does not support acceleration structures");
    MTLAccelerationStructureSizes s=[g_dev accelerationStructureSizesWithDescriptor:as_descriptor(b,0,0,NULL,NULL)];
    uint64_t meta=as_meta_layout(b,NULL,NULL);
    if(storage)*storage=MAX(s.accelerationStructureSize,meta);if(scratch)*scratch=s.buildScratchBufferSize;if(update)*update=s.refitScratchBufferSize;
} }
static void as_evict_locked(uint64_t address, uint64_t guest_size, NvAccel *keep, NSMutableArray *gone) {
    for(NSNumber *key in g_as.allKeys) {
        uint64_t old=key.unsignedLongLongValue;NvAccel *v=g_as[key];
        if(v==keep) continue;
        if(old<address+guest_size && address<old+v.guestSize) { [gone addObject:v];[g_as removeObjectForKey:key]; }
    }
    for(NSNumber *key in g_as_copied.allKeys) {
        uint64_t old=key.unsignedLongLongValue;NvAsCopy *v=g_as_copied[key];
        if(old<address+guest_size && address<old+v.guestSize) { [gone addObject:v];[g_as_copied removeObjectForKey:key]; }
    }
}
static void as_set_guest_size(uint64_t address, NvAccel *a, uint64_t guest_size) {
    NSMutableArray *gone=[NSMutableArray array];
    pthread_mutex_lock(&g_as_mu);
    a.guestSize=guest_size;
    as_evict_locked(address, guest_size, a, gone);
    pthread_mutex_unlock(&g_as_mu);
}
static NvAccel *as_new(uint64_t address,uint64_t metal_size,uint64_t guest_size) {
    (void)as_storage(address,guest_size);
    NvAccel *a=[NvAccel new];NSMutableArray *gone=[NSMutableArray array];
    // The owner lookup, allocation and registry reservation form one transaction
    // with pool_take_out. There is no later republish that can resurrect a pool
    // finalized (or replaced at the same address) while this build is encoded.
    os_unfair_lock_lock(&g_mu);int i=pool_find(address,guest_size);
    if(i<0)MDIE("[RED] acceleration-structure storage was retired before allocation");
    a.pool=g_pools[i].key;a.guestSize=guest_size;a.object=[g_dev newAccelerationStructureWithSize:metal_size];
    if(!a.object)MDIE("[RED] Metal AS allocation of %llu bytes failed",(unsigned long long)metal_size);
    res_add(a.object);
    pthread_mutex_lock(&g_as_mu);if(!g_as)g_as=[NSMutableDictionary dictionary];
    as_evict_locked(address, guest_size, nil, gone);
    g_as[@(address)]=a;pthread_mutex_unlock(&g_as_mu);os_unfair_lock_unlock(&g_mu);return a;
}
static void as_compact_buf(NvAccel *a, int force) {
    if(!force && !(a.flags&NVN_AS_ALLOW_COMPACTION))return;
    if(!a.compactSize) {a.compactSize=[g_dev newBufferWithLength:8 options:MTLResourceStorageModeShared];res_add(a.compactSize);}
}
static void as_measure(NvAccel *a,id<MTL4ComputeCommandEncoder> e,int force) {
    if(!force && !(a.flags&NVN_AS_ALLOW_COMPACTION))return;
    as_compact_buf(a,force);
    [e writeCompactedAccelerationStructureSize:a.object toBuffer:(MTL4BufferRange){a.compactSize.gpuAddress,8}];as_barrier();
    as_clamp_compact(a);
    a.compactFence=g_fence+1;
}
static void as_mtl3_exec(void (^encode)(id<MTLAccelerationStructureCommandEncoder> enc)) {
    static id<MTLSharedEvent> event;
    static MTLSharedEventListener *listener;
    static uint64_t value;
    static int logged;
    if(!logged++) MLOG("acceleration structures: using Metal 3 encoder on classic queue (GPU lacks Apple9 Metal 4 ray tracing)");
    if(!event) {
        event=[g_dev newSharedEvent]; listener=[MTLSharedEventListener new];
        if(!event || !listener) MDIE("[RED] Metal 3 acceleration-structure event allocation failed");
    }
    // Commit pending Metal 4 work (including conversion kernels and g_res additions)
    // before handing off to the classic queue and ordering g_q4 behind its completion.
    sub_cut_(1);
    const uint64_t ready=++value, done=++value;
    const uint64_t frame=atomic_load(&g_cur_frame);
    gpu_tag_begin(frame);
    rec_signal(event,ready);
    void (^work)(id<MTLAccelerationStructureCommandEncoder>)=[encode copy];
    rec_queue_block(^{
        id<MTLCommandBuffer> cb=cl_cb();
        if(!cb) MDIE("[RED] Metal 3 acceleration-structure command buffer allocation failed");
        [cb encodeWaitForEvent:event value:ready];
        id<MTLAccelerationStructureCommandEncoder> enc=[cb accelerationStructureCommandEncoder];
        if(!enc) MDIE("[RED] Metal 3 acceleration-structure encoder creation failed");
        work(enc);
        [enc endEncoding];
        [cb encodeSignalEvent:event value:done];
        [cb addCompletedHandler:^(id<MTLCommandBuffer> doneCb) {
            gpu_tag_done(frame,doneCb.GPUStartTime,doneCb.GPUEndTime);
            if(!doneCb.error) return;
            atomic_store(&g_last_commit_error,1);
            MLOG("[RED] Metal 3 acceleration-structure command buffer error: %s",doneCb.error.description.UTF8String);
            res_top_once(doneCb.error);
            gpu_lost_check(doneCb.error,"acceleration structure");
            if(atomic_load(&g_gpu_lost)) return;
            [event notifyListener:listener atValue:ready block:^(id<MTLSharedEvent> ev, uint64_t current) {
                if(current<done && ev.signaledValue<done) ev.signaledValue=done;
            }];
        }];
        [cb commit];
        os_unfair_lock_lock(&g_res_commit_mu);
        [g_q4 waitForEvent:event value:done];
        os_unfair_lock_unlock(&g_res_commit_mu);
    });
    rec_publish();
    g_last_end_relaxed=0;
}
// Copy-on-write snapshot of `a` before an in-place build, refit, or copy
// overwrites `a.object` and its metadata, so any pending relocation recorded by
// CopyBufferToBuffer receives the geometry that existed at copy time.
static void as_detach_copied(NvAccel *a) {
    if (!a) return;
    NSMutableArray<NvAsCopy *> *refs = nil;
    pthread_mutex_lock(&g_as_mu);
    if (g_as_copied.count) {
        for (NvAsCopy *c in g_as_copied.allValues) {
            if (c.source == a) {
                if (!refs) refs = [NSMutableArray array];
                [refs addObject:c];
            }
        }
    }
    pthread_mutex_unlock(&g_as_mu);
    if (!refs) return;
    NvAccel *snap = [NvAccel new];
    snap.guestSize = a.guestSize;
    snap.guestMetaSize = a.guestMetaSize;
    snap.pool = a.pool;
    snap.flags = a.flags;
    snap.instances = a.instances;
    snap.children = a.children;
    snap.sbt = a.sbt;
    snap.object = [g_dev newAccelerationStructureWithSize:a.object.size];
    if (!snap.object) MDIE("[RED] Metal AS snapshot allocation of %llu bytes failed", (unsigned long long)a.object.size);
    res_add(snap.object);
    if (as_use_mtl3()) {
        blit_raw();
        id<MTLAccelerationStructure> src = a.object, dst = snap.object;
        as_mtl3_exec(^(id<MTLAccelerationStructureCommandEncoder> e) {
            [e copyAccelerationStructure:src toAccelerationStructure:dst];
        });
    } else {
        id<MTL4ComputeCommandEncoder> e = blit();
        as_barrier();
        [e copyAccelerationStructure:a.object toAccelerationStructure:snap.object];
        as_barrier();
    }
    pthread_mutex_lock(&g_as_mu);
    for (NvAsCopy *c in refs) if (c.source == a) c.source = snap;
    pthread_mutex_unlock(&g_as_mu);
}
static void as_exec_build(const p_as_build *p) {
    for(uint64_t i=0;i<p->count;i++) {
        const nvn_as_build *b=&p->builds[i];as_validate(b);
        blit_raw(); // land inline updates before input conversion or AS build
        BOOL instances=b->count && b->geometries[0].type==3;
        uint64_t tri_idx_off=0, tri_blocks_off=0;
        uint64_t meta_size=as_meta_layout(b,&tri_idx_off,&tri_blocks_off);
        uint64_t guest_tlas_gpu=0;
        if(instances && meta_size) {
            if(b->destination_size<meta_size)MDIE("[RED] AS destination has %llu bytes, needs %llu",(unsigned long long)b->destination_size,(unsigned long long)meta_size);
            as_buf tdst=as_buf_range(b->destination,meta_size);
            guest_tlas_gpu=tdst.gpu;
            [dispatch_enc() fillBuffer:tdst.buffer range:NSMakeRange(tdst.offset,0x180) value:0];
            blit_barrier();
        }
        NSArray<NvAccel *> *children=nil;NvAsSbt *sbt=nil;MTLAccelerationStructureDescriptor *d=as_descriptor(b,1,guest_tlas_gpu,&children,&sbt);
        if(instances && meta_size) sbw_note(b->destination,meta_size,SBW_GPU);
        MTLAccelerationStructureSizes s=[g_dev accelerationStructureSizesWithDescriptor:d];
        uint64_t need=b->operation?s.refitScratchBufferSize:s.buildScratchBufferSize;
        if(b->scratch_size<need)MDIE("[RED] AS scratch has %llu bytes, needs %llu",(unsigned long long)b->scratch_size,(unsigned long long)need);
        NvAccel *source=b->operation?as_find(b->source?b->source:b->destination):nil;
        if(b->operation && (!source || !(source.flags&NVN_AS_ALLOW_UPDATE)))MDIE("[RED] AS refit source was not built for updates");
        // A compacted AS remains refittable. Metal requires its actual compacted
        // capacity for the refit destination, not the original build-size query.
        uint64_t guest_size=b->operation?MAX(source.guestSize,meta_size):MAX(s.accelerationStructureSize,meta_size);
        uint64_t metal_size=b->operation?source.object.size:s.accelerationStructureSize;
        if(b->destination_size<guest_size)MDIE("[RED] AS destination has %llu bytes, needs %llu",(unsigned long long)b->destination_size,(unsigned long long)guest_size);
        (void)as_storage(b->destination,b->destination_size);
        if(!instances && meta_size) as_bake_blas(b,meta_size,tri_idx_off,tri_blocks_off);
        NvAccel *previous=as_find(b->destination);
        if(source && source.instances!=instances)MDIE("[RED] AS refit changes the acceleration-structure type");
        // Rebuilding storage in place must preserve its Metal resource ID: a
        // previously built TLAS may still reference this child address. Track the
        // guest footprint separately from the backing Metal AS capacity so reusing
        // a larger allocation for a smaller AS does not falsely evict adjacent ASes.
        NvAccel *a=source && (!b->source || b->source==b->destination)?source:
            previous && previous.instances==instances && previous.object.size>=metal_size?previous:as_new(b->destination,metal_size,guest_size);
        if(a==previous || a==source) { as_detach_copied(a); as_set_guest_size(b->destination,a,guest_size); }
        else args_dirty_all();
        a.flags=b->flags;a.instances=instances;a.children=children;a.sbt=sbt;a.guestMetaSize=meta_size;
        g_as_dirty=1;
        int want_compact=!!(a.flags&NVN_AS_ALLOW_COMPACTION);
        for(uint64_t j=0;j<p->post_count;j++) {
            if(p->post[j].type!=0)MDIE("[RED] AS postbuild report type %u is not implemented",p->post[j].type);
            want_compact=1;
        }
        as_buf scratch=need?as_buf_range(b->scratch,need):(as_buf){nil,0,0,0};
        if(as_use_mtl3()) {
            as_compact_buf(a,want_compact);
            id<MTLAccelerationStructure> dst=a.object, src=source.object;
            id<MTLBuffer> compact=want_compact?a.compactSize:nil;
            unsigned op=b->operation;
            as_mtl3_exec(^(id<MTLAccelerationStructureCommandEncoder> e) {
                if(op)[e refitAccelerationStructure:src descriptor:d destination:dst scratchBuffer:scratch.buffer scratchBufferOffset:scratch.offset];
                else [e buildAccelerationStructure:dst descriptor:d scratchBuffer:scratch.buffer scratchBufferOffset:scratch.offset];
                if(compact)[e writeCompactedAccelerationStructureSize:dst toBuffer:compact offset:0 sizeDataType:MTLDataTypeULong];
            });
            if(compact) { as_clamp_compact(a); a.compactFence=g_fence+1; }
        } else {
            id<MTL4ComputeCommandEncoder> e=dispatch_enc();MTL4BufferRange scratch4={scratch.gpu,scratch.length};
            as_barrier();
            if(b->operation)[e refitAccelerationStructure:source.object descriptor:(MTL4AccelerationStructureDescriptor *)d destination:a.object scratchBuffer:scratch4];
            else [e buildAccelerationStructure:a.object descriptor:(MTL4AccelerationStructureDescriptor *)d scratchBuffer:scratch4];
            as_barrier();
            as_measure(a,e,want_compact);
        }
        if(p->post_count) {
            id<MTL4ComputeCommandEncoder> e=dispatch_enc();
            for(uint64_t j=0;j<p->post_count;j++) {
                if(p->post[j].address>UINT64_MAX-i*8)MDIE("[RED] AS postbuild destination address overflows");
                (void)as_buf_range(p->post[j].address+i*8,8);void *buffer;uint64_t off;if(!mtl_addr(p->post[j].address+i*8,8,&buffer,&off))MDIE("[RED] AS postbuild destination is unavailable");
                [e copyFromBuffer:a.compactSize sourceOffset:0 toBuffer:(__bridge id<MTLBuffer>)buffer destinationOffset:off size:8];
                sbw_note(p->post[j].address+i*8,8,SBW_GPU);as_barrier();
            }
        }
    }
}
static void as_exec_copy(const p_as_copy *p) {
    int relocate = p->mode == 2;
    NvAccel *source = nil;
    if (relocate) {
        pthread_mutex_lock(&g_as_mu);
        NvAsCopy *copied = g_as_copied[@(p->destination)];
        if (copied) { source = copied.source; [g_as_copied removeObjectForKey:@(p->destination)]; }
        pthread_mutex_unlock(&g_as_mu);
        if (!source) {
            if (as_find(p->destination)) return; // already resident at destination (no-op relocate)
            MDIE("[RED] AS relocate destination %#llx has no copied acceleration structure", (unsigned long long)p->destination);
        }
        static int rlog;
        if (rlog++ < 4) MLOG("AS relocate: dst=%#llx guest=%#llx metal=%#llx inst=%d",
            (unsigned long long)p->destination, (unsigned long long)source.guestSize, (unsigned long long)source.object.size, (int)source.instances);
    } else {
        source = as_find(p->source);
        if (!source) MDIE("[RED] AS copy source %#llx was not built", (unsigned long long)p->source);
    }
    uint64_t guest_size=source.guestSize, metal_size=source.object.size;
    int compact_mode = p->mode == 1;
    if(compact_mode) {
        if(!(source.flags&NVN_AS_ALLOW_COMPACTION) || !source.compactSize)MDIE("[RED] AS compaction source has no measured compacted size");
        // Metal AS allocation is CPU-only. An immediate compact must complete the
        // real GPU size query first; a later-submit compact usually has it already.
        if(atomic_load(&g_done)<source.compactFence) {mtl_sub_commit();mtl_finish();mtl_sub_begin();}
        memcpy(&guest_size,source.compactSize.contents,8);if(!guest_size || guest_size>MAX(source.object.size,source.guestSize))MDIE("[RED] Metal returned invalid compacted AS size %llu",(unsigned long long)guest_size);
        metal_size=MIN(guest_size,source.object.size);
    }
    (void)as_storage(p->destination,guest_size);
    if (!relocate && p->destination < p->source + source.guestSize && p->source < p->destination + guest_size)
        MDIE("[RED] AS copy source and destination storage overlap");
    NvAccel *previous=as_find(p->destination);
    NvAccel *a=(previous && previous!=source && previous.instances==source.instances && previous.object.size>=metal_size)?previous:as_new(p->destination,metal_size,guest_size);
    if(a==previous) { as_detach_copied(a); as_set_guest_size(p->destination,a,guest_size); }
    else args_dirty_all();
    a.flags=source.flags;a.instances=source.instances;a.children=source.children;a.sbt=source.sbt;a.guestMetaSize=source.guestMetaSize;
    g_as_dirty=1;
    if(!relocate && source.guestMetaSize) {
        as_buf sdst=as_buf_range(p->source,source.guestMetaSize), ddst=as_buf_range(p->destination,source.guestMetaSize);
        [dispatch_enc() copyFromBuffer:sdst.buffer sourceOffset:sdst.offset toBuffer:ddst.buffer destinationOffset:ddst.offset size:source.guestMetaSize];
        blit_barrier();
        sbw_note(p->destination,source.guestMetaSize,SBW_GPU);
    }
    if(as_use_mtl3()) {
        blit_raw();
        as_compact_buf(a,0);
        id<MTLAccelerationStructure> src=source.object, dst=a.object;
        id<MTLBuffer> compact=(a.flags&NVN_AS_ALLOW_COMPACTION)?a.compactSize:nil;
        as_mtl3_exec(^(id<MTLAccelerationStructureCommandEncoder> e) {
            if(compact_mode)[e copyAndCompactAccelerationStructure:src toAccelerationStructure:dst];
            else [e copyAccelerationStructure:src toAccelerationStructure:dst];
            if(compact)[e writeCompactedAccelerationStructureSize:dst toBuffer:compact offset:0 sizeDataType:MTLDataTypeULong];
        });
        if(compact) { as_clamp_compact(a); a.compactFence=g_fence+1; }
    } else {
        id<MTL4ComputeCommandEncoder> e=blit();
        as_barrier();
        if(compact_mode)[e copyAndCompactAccelerationStructure:source.object toAccelerationStructure:a.object];else[e copyAccelerationStructure:source.object toAccelerationStructure:a.object];
        as_barrier();as_measure(a,e,0);
    }
}
static void as_exec_bind(const p_bind_as *p) {
    if(p->stage>=9 || p->index>=32)MDIE("[RED] invalid acceleration-structure binding stage %u slot %u",p->stage,p->index);
    if(S.acceleration[p->stage][p->index]!=p->address) {
        S.acceleration[p->stage][p->index]=p->address;
        if(p->stage<NVN_RESOURCE_STAGES) args_dirty_as(p->stage);
    }
}
