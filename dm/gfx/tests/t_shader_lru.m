// Regression suite for Axe 1 (shader & archive RAM reduction):
// 1. Lazy c1_store allocation, all-zero sharing, and per-key deduplication (DM_NVN_C1_LAZY).
// 2. WarmShaderMeta key parity with arch_key/arch_key3 and zero-MTLLibrary compile-only warm hit.
// 3. NvShader LRU eviction, scoped pin preservation, and lazy re-hydration of late PSO variants (DM_NVN_SHLIB_LRU_MB).
// 4. All encode_args* paths + shader_arg_len with sh->ae == nil.
// 5. Side-loader state reset on eviction and clean re-hydration (pull_fn, vin_fn, at_fn, lo_fn, typed_fn, bf_fn, bc_vs_fn).
// 6. Shared MTLFunction identity refcounting + async pin protection (fn4_note kept until last owner + async job drop).
// 7. DMArchLazy LRU cap (ARCH_OPEN_CAP) and arch_trim_cold materialization/eviction.
// 8. DM_MSL_IMG_DONTNEED safety guard (!g_warm_running && sl->base != NULL).
#include "../nvn/nvn_mtl.m"
#include <sys/mman.h>

uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define EXPECT(name, want, ...) do { \
    uint64_t w_ = (uint64_t)(want), g_ = (uint64_t)(__VA_ARGS__); \
    checks++; \
    if (w_ != g_) { \
        fprintf(stderr, "FAIL %s: expected %llu, got %llu\n", (name), (unsigned long long)w_, (unsigned long long)g_); \
        failed++; \
    } \
} while (0)

static int run_sh(NSString *cmd) {
    int r = system(cmd.UTF8String);
    return WIFEXITED(r) ? WEXITSTATUS(r) : -1;
}

static void put_file(NSString *path, NSString *text) {
    [NSFileManager.defaultManager createDirectoryAtPath:path.stringByDeletingLastPathComponent
                            withIntermediateDirectories:YES attributes:nil error:nil];
    [text writeToFile:path atomically:YES encoding:NSUTF8StringEncoding error:nil];
}

static int compile_lib(NSString *dir, NSString *name, NSString *src) {
    put_file([NSString stringWithFormat:@"%@/%@.metal", dir, name], src);
    return run_sh([NSString stringWithFormat:
        @"cd %@ && xcrun -sdk macosx metal -c %@.metal -o %@.air && "
        @"xcrun -sdk macosx metallib %@.air -o %@.metallib && rm -f %@.metal %@.air",
        dir, name, name, name, name, name, name]);
}

static NSString *hex_of(const uint8_t *p, size_t n) {
    NSMutableString *s = [NSMutableString stringWithCapacity:n * 2];
    for (size_t i = 0; i < n; i++) [s appendFormat:@"%02x", p[i]];
    return s;
}

static void test_c1_lazy_and_dedup(NSString *msl) {
    // Prepare reflection JSON + metallib with a constant buffer c1_len = 64.
    NSData *baseLib = [NSData dataWithContentsOfFile:[msl stringByAppendingPathComponent:@"v_c1_b.metallib"]];
    EXPECT("c1 setup: fixture metallib exists", 1, baseLib.length > 0);
    uint8_t zero_bytes[64] = {0};
    uint8_t nz_bytes[64] = {0};
    for (int i = 0; i < 64; i++) nz_bytes[i] = (uint8_t)(0xA0 + i);
    NSString *z_hex = hex_of(zero_bytes, sizeof zero_bytes);
    NSString *nz_hex = hex_of(nz_bytes, sizeof nz_bytes);

    [baseLib writeToFile:[msl stringByAppendingPathComponent:@"c1zero_b.metallib"] atomically:YES];
    put_file([msl stringByAppendingPathComponent:@"c1zero_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\",\"c1\":\"%@\",\"vertex_inputs\":[]}", DMSH_CHAIN, z_hex]);

    [baseLib writeToFile:[msl stringByAppendingPathComponent:@"c1nz_b.metallib"] atomically:YES];
    put_file([msl stringByAppendingPathComponent:@"c1nz_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\",\"entry_z\":\"main0_z\",\"c1\":\"%@\",\"vertex_inputs\":[]}", DMSH_CHAIN, nz_hex]);

    // Ensure DM_NVN_C1_LAZY is active.
    setenv("DM_NVN_C1_LAZY", "1", 1);
    uint64_t alloc0 = g_c1_alloc_bytes;
    NvShader *shz = shader_load(@"c1zero_b", 0, 0);
    EXPECT("c1 lazy: zero shader loaded", 1, shz != nil && shz->rf.has_c1);
    if (!shz) return;
    EXPECT("c1 lazy: zero shader has no eager alloc", alloc0, g_c1_alloc_bytes);
    c1_ensure(shz);
    EXPECT("c1 lazy: all-zero c1 marks c1_dead and allocates 0 bytes", 1, shz->c1_dead && !shz->c1buf && g_c1_alloc_bytes == alloc0);
    EXPECT("c1 lazy: shared zero_bank provides valid GPU address", 1, zero_bank() != nil && zero_bank_gpu() != 0);

    NvShader *sh1 = shader_load_z(@"c1nz_b", 0, 0, 0, 1);
    EXPECT("c1 lazy: non-zero shader loaded", 1, sh1 != nil && sh1->rf.has_c1);
    if (!sh1) return;
    EXPECT("c1 lazy: shader_load_z does NOT allocate c1 eagerly", 1, !sh1->c1buf && g_c1_alloc_bytes == alloc0);
    c1_ensure(sh1);
    EXPECT("c1 lazy: c1_ensure lazily allocates bank", 1, sh1->c1buf != nil && g_c1_alloc_bytes > alloc0);
    uint64_t alloc1 = g_c1_alloc_bytes;

    // Second depth variant of the same shader key deduplicates into the first slice.
    NvShader *sh2 = shader_load_z(@"c1nz_b", 0, 0, 1, 2);
    EXPECT("c1 lazy: second variant loaded", 1, sh2 != nil);
    if (!sh2) return;
    c1_ensure(sh2);
    EXPECT("c1 lazy: duplicate key shares c1buf/c1_gpu/c1off with zero extra bank bytes", 1,
           sh2->c1buf == sh1->c1buf && sh2->c1_gpu == sh1->c1_gpu && sh2->c1off == sh1->c1off && g_c1_alloc_bytes == alloc1);
}

static void test_warm_meta_parity(NSString *msl) {
    NSString *vp = [msl stringByAppendingPathComponent:@"v_meta_b.metallib"];
    NSString *fp = [msl stringByAppendingPathComponent:@"f_meta_b.metallib"];
    NvShader *vs = shader_load(@"v_meta_b", 0, 0);
    NvShader *fs = shader_load(@"f_meta_b", 1, 0);
    EXPECT("warm_meta: shaders loaded", 1, vs != nil && fs != nil);
    if (!vs || !fs) return;

    pso_key k = {0};
    pso_key_fill(&k, vs, fs, (const uint32_t[8]){MTLPixelFormatRGBA8Unorm,0,0,0,0,0,0,0}, 0, 0, 1, 0);
    k.border = 1;
    k.pool_mark_off = 1;
    k.sparse = 1;

    MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, nil, 0);
    EXPECT("warm_meta: pso_desc valid", 1, d != nil);
    uint64_t off = pso_off(&k, fs, 0);
    MTL4RenderPipelineDescriptor *b = pso_desc4(d, !pso_whole_direct(d), off);
    EXPECT("warm_meta: pso_desc4 valid", 1, b != nil);
    uint64_t want_k2 = arch_key(b);
    uint64_t want_k3 = arch_key3(b);
    EXPECT("warm_meta: arch_key/arch_key3 non-zero", 1, want_k2 != 0 && want_k3 != 0);

    NSData *vbytes = [NSData dataWithContentsOfFile:vp];
    NSData *fbytes = [NSData dataWithContentsOfFile:fp];
    NSDictionary<NSString *, NSNumber *> *vc = mtlb_parse_consts(vbytes.bytes, vbytes.length);
    NSDictionary<NSString *, NSNumber *> *fc = mtlb_parse_consts(fbytes.bytes, fbytes.length);
    EXPECT("warm_meta: mtlb_parse_consts parsed both", 1, vc != nil && fc != nil);
    WarmShaderMeta *vm = [WarmShaderMeta new];
    vm->stage = 0;
    vm->lib_tag = lib_digest(vbytes.bytes, vbytes.length);
    vm->entry = @"main0";
    vm->fc_mask = [vc[@"main0"] unsignedIntValue];
    WarmShaderMeta *fm = [WarmShaderMeta new];
    fm->stage = 1;
    fm->lib_tag = lib_digest(fbytes.bytes, fbytes.length);
    fm->entry = @"main0";
    fm->fc_mask = [fc[@"main0"] unsignedIntValue];
    EXPECT("warm_meta: parsed expected fc_mask bits", 1,
           vm->fc_mask == META_FC_BORDER &&
           fm->fc_mask == (META_FC_BZ | META_FC_ROP | META_FC_POOL_MARK | META_FC_SPARSE));

    uint64_t got_k2 = 0, got_k3 = 0;
    EXPECT("warm_meta: meta_render_desc_keys succeeded", 1, meta_render_desc_keys(&k, vm, fm, 0, off, &got_k2, &got_k3));
    EXPECT("warm_meta: k2 parity with arch_key", want_k2, got_k2);
    EXPECT("warm_meta: k3 parity with arch_key3", want_k3, got_k3);

    // Verify warm_meta_try_task hits g_arch_ix without populating g_shcache.
    nvn_hmap saved_ix = g_arch_ix;
    g_arch_ix = (nvn_hmap){.klen = sizeof(uint64_t)};
    NSString *dummy = @"dummy";
    nvn_hm_put(&g_arch_ix, &got_k2, (__bridge void *)dummy);
    os_unfair_lock_lock(&g_warm_meta_lock);
    if (!g_warm_meta_dict) g_warm_meta_dict = [NSMutableDictionary dictionary];
    g_warm_meta_dict[shcache_key(@"v_meta_b", 0, 0)] = vm;
    g_warm_meta_dict[shcache_key(@"f_meta_b", 1, 0)] = fm;
    os_unfair_lock_unlock(&g_warm_meta_lock);
    os_unfair_lock_lock(&g_shcache_lock);
    [g_shcache removeAllObjects];
    os_unfair_lock_unlock(&g_shcache_lock);

    WarmTask *wt = [WarmTask new];
    wt->kind = 1;
    wt->vkey = @"v_meta_b";
    wt->fkey = @"f_meta_b";
    wt->rs = [NSMutableArray array];
    pso_skey sk = {0};
    sk.k = k;
    sk.vs_stage = 0;
    sk.fs_stage = 1;
    [wt->rs addObject:[NSData dataWithBytes:&sk length:sizeof sk]];

    atomic_store(&g_warm_compile_only, 1);
    uint64_t hits0 = atomic_load(&g_warm_arch_hits);
    EXPECT("warm_meta: warm_meta_try_task hits archive index", 1, warm_meta_try_task(wt, 0));
    EXPECT("warm_meta: g_warm_arch_hits incremented", hits0 + 1, atomic_load(&g_warm_arch_hits));
    os_unfair_lock_lock(&g_shcache_lock);
    NSUInteger shcache_cnt = g_shcache.count;
    os_unfair_lock_unlock(&g_shcache_lock);
    EXPECT("warm_meta: zero NvShaders materialized into g_shcache", 0, shcache_cnt);

    os_unfair_lock_lock(&g_warm_meta_lock);
    [g_warm_meta_dict removeAllObjects];
    os_unfair_lock_unlock(&g_warm_meta_lock);
    atomic_store(&g_warm_compile_only, 0);
    nvn_hm_clear(&g_arch_ix, NULL);
    g_arch_ix = saved_ix;
}

static void test_lru_evict_rehydrate_and_encode_args(NSString *msl) {
    (void)msl;
    nvn_sh_lru_reset_for_test();
    setenv("DM_NVN_SHLIB_LRU_MB", "1", 1);

    NvShader *s1 = shader_load(@"v_c1_b", 0, 0);
    NvShader *s2 = shader_load(@"f_arg_b", 1, 0);
    EXPECT("lru: shaders loaded", 1, s1 != nil && s2 != nil && s1->lru_ent != NULL && s2->lru_ent != NULL);
    if (!s1 || !s2) return;

    // Inflate side bytes via LRU accounting to deterministically exceed 1 MiB cap without 100 shaders.
    nvn_sh_lru_add_bytes(s1->lru_ent, 700u * 1024u);
    nvn_sh_lru_add_bytes(s2->lru_ent, 700u * 1024u);

    // Pin s2 while trimming: only s1 should be evicted!
    nvn_shader_pin_t pin;
    sh_pin_1(&pin, s2);
    uint32_t ev = nvn_sh_lru_trim(1ull << 20, &g_sh_lru_ops, NULL);
    EXPECT("lru: unpinned s1 evicted while pinned s2 kept", 1, ev >= 1 && s1->fn == nil && s2->fn != nil);
    EXPECT("lru: immutable has_fn preserved on evicted s1", 1, sh_has_fn(s1));
    sh_pin_end(&pin);

    // Verify late PSO variant re-hydrates s1 lazily via sh_pin_2.
    nvn_sh_lru_stats_t st0 = {0};
    nvn_sh_lru_stats(&st0);
    sh_pin_2(&pin, s1, s2);
    EXPECT("lru: s1 lazily re-hydrated under pin", 1, s1->fn != nil);
    pso_key k = {0};
    pso_key_fill(&k, s1, s2, (const uint32_t[8]){MTLPixelFormatRGBA8Unorm,0,0,0,0,0,0,0}, 0, 0, 1, 0);
    MTLRenderPipelineDescriptor *d = pso_desc(&k, s1, s2, nil, 0);
    NSError *err = nil;
    id<MTLRenderPipelineState> ps = d ? pso_build(d, 0, &err) : nil;
    EXPECT("lru: late PSO built after re-hydration", 1, ps != nil);
    sh_pin_end(&pin);

    nvn_sh_lru_stats_t st1 = {0};
    nvn_sh_lru_stats(&st1);
    EXPECT("lru: rehydration counter incremented", 1, st1.rehydrations > st0.rehydrations);

    // Test all encode_args* sites on s2 where s2->ae == nil and s2->rf.nb > 0.
    EXPECT("encode_args: s2->ae is nil and rf.nb > 0", 1, s2->ae == nil && s2->rf.nb > 0);
    EXPECT("encode_args: shader_arg_len > 0", 1, shader_arg_len(s2) > 0 && s2->arg_len > 0);

    // Encode a real Metal 4 render & compute pass exercising encode_args, encode_args_full,
    // encode_args_patch_cb, encode_args_patch_pool, and encode_args_slow.
    id<MTL4CommandAllocator> alloc = [g_dev newCommandAllocator];
    id<MTL4CommandBuffer> cb = [g_dev newCommandBuffer];
    [cb beginCommandBufferWithAllocator:alloc];
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:8 height:8 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget;
    id<MTLTexture> rt = [g_dev newTextureWithDescriptor:td];
    res_add(rt);
    MTL4RenderPassDescriptor *rpd = [MTL4RenderPassDescriptor new];
    rpd.colorAttachments[0].texture = rt;
    rpd.colorAttachments[0].loadAction = MTLLoadActionClear;
    rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTL4RenderCommandEncoder> re = [cb renderCommandEncoderWithDescriptor:rpd];
    EXPECT("encode_args: render encoder created", 1, re != nil);
    if (re) {
        id ren = (id)re;
        g_enc = re;
        S.ubo[1][0].addr = 0x20000000;
        S.ubo[1][0].size = 256;
        args_dirty_all();
        (void)encode_args_full(ren, s2, 1, 1, NULL);
        args_dirty_all();
        (void)encode_args(ren, s2, 1, 1);
        (void)encode_args_patch_cb(ren, s2, 1, 1);
        (void)encode_args_patch_pool(ren, s2, 1, 1, 1);
        (void)encode_args_slow(ren, s2, 1, 1, NULL, shader_arg_len(s2), 1);
        g_enc = nil;
        [re endEncoding];
    }
    [cb endCommandBuffer];
    EXPECT("encode_args: arg_len remained valid across all 5 helpers with ae==nil", 1, s2->ae == nil && s2->arg_len > 0);
}

static void test_side_fns_reset_and_rehydrate(NSString *msl) {
    // Prepare side libraries (_bp, _bv, _bx, _bd, _bf) for v_side_b and f_side_b.
    NSString *vsrc = @"#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; };\n"
        "vertex V main0(uint id [[vertex_id]]) { V o; o.p = float4(0, 0, 0, 1); return o; }\n"
        "vertex V main0_wl(uint id [[vertex_id]]) { V o; o.p = float4(0, 0, 0, 1); return o; }\n";
    NSString *bdsrc = @"#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; float4 c [[user(locn0)]]; };\n"
        "vertex V main0_bc(uint id [[vertex_id]]) { V o; o.p = float4(0, 0, 0, 1); o.c = o.p; return o; }\n";
    NSString *fsrc = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "fragment float4 main0() { return float4(1, 0, 0, 1); }\n";
    NSString *bxsrc = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "fragment float4 main0_a() { return float4(1, 0, 0, 1); }\n"
        "fragment float4 main0_l() { return float4(1, 0, 0, 1); }\n"
        "fragment float4 main0_u() { return float4(1, 0, 0, 1); }\n";
    NSString *bfsrc = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "fragment float4 main0_f() { return float4(1, 0, 0, 1); }\n";
    if (compile_lib(msl, @"v_side_b", vsrc) || compile_lib(msl, @"v_side_bp", vsrc) ||
        compile_lib(msl, @"v_side_bv", vsrc) || compile_lib(msl, @"v_side_bd", bdsrc) ||
        compile_lib(msl, @"f_side_b", fsrc) || compile_lib(msl, @"f_side_bx", bxsrc) ||
        compile_lib(msl, @"f_side_bf", bfsrc)) {
        EXPECT("side_fn: compile fixture metallibs", 0, 1);
        return;
    }
    put_file([msl stringByAppendingPathComponent:@"v_side_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\",\"pull\":{\"entry\":\"main0\"},\"vin\":{\"entry\":\"main0\",\"shadow\":[{\"location\":0,\"uint\":16,\"sint\":17}]},\"bias_depth\":{\"entry\":\"main0_bc\"},\"vertex_inputs\":[{\"location\":0,\"msl_type\":\"float4\"}]}", DMSH_CHAIN]);
    put_file([msl stringByAppendingPathComponent:@"f_side_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\",\"alpha\":{\"entry\":\"main0_a\"},\"logic\":{\"entry\":\"main0_l\"},\"entry_u\":\"main0_u\",\"entry_u_side\":true}", DMSH_CHAIN]);

    setenv("DM_NVN_SHLIB_LRU_MB", "64", 1);
    NvShader *vs = shader_load(@"v_side_b", 0, 0);
    NvShader *fs = shader_load(@"f_side_b", 1, 0);
    EXPECT("side_fn: shaders loaded", 1, vs != nil && fs != nil);
    if (!vs || !fs) return;

    nvn_shader_pin_t pin;
    sh_pin_2(&pin, vs, fs);
    EXPECT("side_fn: pull_fn loads", 1, pull_fn(vs) != nil && vs->pfn_state == 1);
    EXPECT("side_fn: vin_fn loads", 1, vin_fn(vs) != nil && vs->vfn_state == 1);
    EXPECT("side_fn: bc_vs_fn loads", 1, bc_vs_fn(vs, 0) != nil && vs->bdlib_state == 1);
    EXPECT("side_fn: at_fn loads", 1, at_fn(fs, fs->fn) != nil && fs->afn_state == 1);
    EXPECT("side_fn: lo_fn loads", 1, lo_fn(fs, fs->fn, 0) != nil && fs->lfn_state == 1);
    int fx[32]; for (int i = 0; i < 32; i++) fx[i] = -1;
    uint8_t lmap[8] = {0,1,2,3,4,5,6,7};
    EXPECT("side_fn: bf_fn loads", 1, bf_fn(fs, fx, 1, lmap) != nil && fs->bffn.count > 0);
    EXPECT("side_fn: typed_fn loads", 1, typed_fn(fs, 1, 0, 0, 0, 0, 0) != nil);
    sh_pin_end(&pin);

    // Evict both shaders through the real LRU path so hydrated flags clear and re-hydration runs on sh_pin_2.
    nvn_sh_lru_add_bytes(vs->lru_ent, 700u * 1024u);
    nvn_sh_lru_add_bytes(fs->lru_ent, 700u * 1024u);
    uint32_t ev_side = nvn_sh_lru_trim(1, &g_sh_lru_ops, NULL);
    EXPECT("side_fn: LRU trim evicted both unpinned shaders", 1, ev_side >= 2);
    EXPECT("side_fn: evicted states reset to 0", 1,
           vs->pfn_state == 0 && vs->vfn_state == 0 && vs->bdlib_state == 0 &&
           fs->afn_state == 0 && fs->lfn_state == 0 && fs->ulib_state == 0 &&
           fs->bffn.count == 0 && vs->pfn == nil && vs->vfn == nil && vs->bdlib == nil && fs->alib == nil && fs->llib == nil);

    // Re-pin and re-hydrate every side loader.
    sh_pin_2(&pin, vs, fs);
    EXPECT("side_fn: pull_fn re-hydrates", 1, pull_fn(vs) != nil && vs->pfn_state == 1);
    EXPECT("side_fn: vin_fn re-hydrates", 1, vin_fn(vs) != nil && vs->vfn_state == 1);
    EXPECT("side_fn: bc_vs_fn re-hydrates", 1, bc_vs_fn(vs, 0) != nil && vs->bdlib_state == 1);
    EXPECT("side_fn: at_fn re-hydrates", 1, at_fn(fs, fs->fn) != nil && fs->afn_state == 1);
    EXPECT("side_fn: lo_fn re-hydrates", 1, lo_fn(fs, fs->fn, 0) != nil && fs->lfn_state == 1);
    EXPECT("side_fn: bf_fn re-hydrates", 1, bf_fn(fs, fx, 1, lmap) != nil);
    EXPECT("side_fn: typed_fn re-hydrates", 1, typed_fn(fs, 1, 0, 0, 0, 0, 0) != nil);
    sh_pin_end(&pin);
}

static void test_shared_fn_refcount_and_async_pin(NSString *msl) {
    id<MTLLibrary> lib = lib_from_file([msl stringByAppendingPathComponent:@"v_c1_b.metallib"], NULL);
    id<MTLFunction> shared = fn4_note([lib newFunctionWithName:@"main0"], lib, @"main0", nil);
    EXPECT("shared_fn: fn4_of initially attached", 1, fn4_of(shared) != nil);

    // Unowned async pin/unpin (not retained by any NvShader) must preserve g_fn4_tag!
    nvn_fn_pin_async((__bridge const void *)shared);
    nvn_fn_unpin_async((__bridge const void *)shared, fn_lru_detach_zero);
    EXPECT("shared_fn: unowned async pin/unpin preserves fn4_of", 1, fn4_of(shared) != nil);

    // Two NvShaders retain same function identity: detaches only when BOTH release AND async pin finishes.
    nvn_fn_lru_retain((__bridge const void *)shared);
    nvn_fn_lru_retain((__bridge const void *)shared);
    nvn_fn_lru_release((__bridge const void *)shared, fn_lru_detach_zero);
    EXPECT("shared_fn: still attached while 2nd shader holds ref", 1, fn4_of(shared) != nil);

    nvn_fn_pin_async((__bridge const void *)shared);
    nvn_fn_lru_release((__bridge const void *)shared, fn_lru_detach_zero);
    EXPECT("shared_fn: still attached while async pin is active", 1, fn4_of(shared) != nil);

    nvn_sh_lru_stats_t st0 = {0};
    nvn_sh_lru_stats(&st0);
    nvn_fn_unpin_async((__bridge const void *)shared, fn_lru_detach_zero);
    nvn_sh_lru_stats_t st1 = {0};
    nvn_sh_lru_stats(&st1);
    EXPECT("shared_fn: detached after last shader + async unpin", 1, fn4_of(shared) == nil && st1.fn_tags_detached == st0.fn_tags_detached + 1);
}

static void test_arch_lazy_lru(NSString *root, NSString *msl) {
    if (!nvn_arch_trim_on()) return;
    // Capture one tiny pipeline into an archive file and clone it ARCH_OPEN_CAP + 3 times.
    NSString *adir = [root stringByAppendingPathComponent:@"lazy_arch"];
    [NSFileManager.defaultManager createDirectoryAtPath:adir withIntermediateDirectories:YES attributes:nil error:nil];
    id<MTLLibrary> vl = lib_from_file([msl stringByAppendingPathComponent:@"v_c1_b.metallib"], NULL);
    id<MTLLibrary> fl = lib_from_file([msl stringByAppendingPathComponent:@"f_arg_b.metallib"], NULL);
    MTL4RenderPipelineDescriptor *d = [MTL4RenderPipelineDescriptor new];
    MTL4LibraryFunctionDescriptor *vfd = [MTL4LibraryFunctionDescriptor new]; vfd.library = vl; vfd.name = @"main0";
    MTL4LibraryFunctionDescriptor *ffd = [MTL4LibraryFunctionDescriptor new]; ffd.library = fl; ffd.name = @"main0";
    d.vertexFunctionDescriptor = vfd;
    d.fragmentFunctionDescriptor = ffd;
    d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;

    NSError *err = nil;
    id<MTL4Archive> baseArch = nil;
    NSString *seedPath = [adir stringByAppendingPathComponent:@"seed.mtl4a"];
    MTL4PipelineDataSetSerializerDescriptor *sdesc = [MTL4PipelineDataSetSerializerDescriptor new];
    sdesc.configuration = MTL4PipelineDataSetSerializerConfigurationCaptureBinaries;
    id<MTL4PipelineDataSetSerializer> pds = [g_dev newPipelineDataSetSerializerWithDescriptor:sdesc];
    MTL4CompilerTaskOptions *opts = [MTL4CompilerTaskOptions new];
    if (pds) {
        MTL4CompilerDescriptor *cd = [MTL4CompilerDescriptor new];
        cd.pipelineDataSetSerializer = pds;
        id<MTL4Compiler> cser = [g_dev newCompilerWithDescriptor:cd error:&err];
        id<MTLRenderPipelineState> ps = cser ? [cser newRenderPipelineStateWithDescriptor:d compilerTaskOptions:opts error:&err] : nil;
        if (ps) [pds serializeAsArchiveAndFlushToURL:[NSURL fileURLWithPath:seedPath] error:&err];
        baseArch = arch_file_ok(seedPath) ? arch_open(seedPath, nil) : nil;
    }
    EXPECT("arch_lazy: seed archive created", 1, baseArch != nil);
    if (!baseArch) return;

    int total = ARCH_OPEN_CAP + 3;
    NSMutableArray<DMArchLazy *> *lazies = [NSMutableArray arrayWithCapacity:total];
    for (int i = 0; i < total; i++) {
        NSString *p = [adir stringByAppendingFormat:@"/part-%02d.mtl4a", i];
        [NSFileManager.defaultManager copyItemAtPath:seedPath toPath:p error:nil];
        DMArchLazy *lz = (DMArchLazy *)arch_lazy_open(p, NULL);
        EXPECT("arch_lazy: lazy handle created", 1, lz != nil && lz->real == nil);
        [lazies addObject:lz];
    }
    for (int i = 0; i < total; i++) {
        id<MTL4Archive> r = arch_materialize((id<MTL4Archive>)lazies[i]);
        EXPECT("arch_lazy: materialize succeeds", 1, r != nil);
        EXPECT("arch_lazy: newRenderPipelineState works", 1, [lazies[i] newRenderPipelineStateWithDescriptor:d error:nil] != nil);
    }
    int open_cnt = 0;
    for (DMArchLazy *lz in lazies) if (lz->real != nil) open_cnt++;
    EXPECT("arch_lazy: open count capped at ARCH_OPEN_CAP", 1, open_cnt <= ARCH_OPEN_CAP && g_arch_lru_n <= ARCH_OPEN_CAP);

    // Recent handles must NOT be evicted by age-gated trim; zero-age trim closes all handles.
    arch_trim_cold(0, 30000000000ull);
    open_cnt = 0;
    for (DMArchLazy *lz in lazies) if (lz->real != nil) open_cnt++;
    EXPECT("arch_lazy: idle-gated trim keeps recent open handles", 1, open_cnt > 0);
    arch_trim_cold(0, 0);
    open_cnt = 0;
    for (DMArchLazy *lz in lazies) if (lz->real != nil) open_cnt++;
    EXPECT("arch_lazy: arch_trim_cold(0, 0) closes all handles", 0, open_cnt);
    EXPECT("arch_lazy: re-materialize after trim works", 1, [lazies[0] newRenderPipelineStateWithDescriptor:d error:nil] != nil);
    arch_trim_cold(0, 0);
    EXPECT("NvShader: compact instance size <= 2048 bytes", 1, class_getInstanceSize([NvShader class]) <= 2048);
}

static void test_msl_img_dontneed_guard(void) {
    size_t pg = (size_t)getpagesize();
    void *buf = mmap(NULL, pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    EXPECT("dontneed: mmap anon succeeded", 1, buf != MAP_FAILED);
    if (buf == MAP_FAILED) return;

    msl_img_slot_t saved_slot0 = g_msl_slots[0];
    int saved_warm = atomic_load(&g_warm_running);

    g_msl_slots[0].base = (const uint8_t *)buf;
    g_msl_slots[0].len = pg;
    atomic_store(&g_msl_slots[0].whole_state, 1);

    // When g_warm_running == 1, msl_img_advise_dontneed must skip madvise.
    setenv("DM_MSL_IMG_DONTNEED", "1", 1);
    atomic_store(&g_warm_running, 1);
    memset(buf, 0x5A, pg);
    msl_img_advise_dontneed();
    EXPECT("dontneed: skipped while g_warm_running == 1", 0x5A, ((uint8_t *)buf)[0]);

    // When g_warm_running == 0 and DM_MSL_IMG_DONTNEED=0, still skipped.
    setenv("DM_MSL_IMG_DONTNEED", "0", 1);
    atomic_store(&g_warm_running, 0);
    msl_img_advise_dontneed();
    EXPECT("dontneed: skipped when DM_MSL_IMG_DONTNEED=0", 0x5A, ((uint8_t *)buf)[0]);

    // When g_warm_running == 0 and DM_MSL_IMG_DONTNEED=1, executes safely; NULL base also safe.
    setenv("DM_MSL_IMG_DONTNEED", "1", 1);
    msl_img_advise_dontneed();
    g_msl_slots[0].base = NULL;
    msl_img_advise_dontneed();
    EXPECT("dontneed: NULL base does not crash", 1, 1);

    g_msl_slots[0] = saved_slot0;
    atomic_store(&g_warm_running, saved_warm);
    munmap(buf, pg);
}

int main(void) { @autoreleasepool {
    char tmp[PATH_MAX];
    snprintf(tmp, sizeof tmp, "%s/t_shader_lru.XXXXXX", getenv("TMPDIR") ?: "/tmp");
    if (!mkdtemp(tmp)) abort();
    NSString *root = @(tmp);
    NSString *msl = [root stringByAppendingFormat:@"/msl/b-%s", DMSH_CHAIN];
    NSString *tables = [root stringByAppendingPathComponent:@"tables"];
    [NSFileManager.defaultManager createDirectoryAtPath:msl withIntermediateDirectories:YES attributes:nil error:nil];
    [NSFileManager.defaultManager createDirectoryAtPath:tables withIntermediateDirectories:YES attributes:nil error:nil];

    NSString *v_c1 = @"#include <metal_stdlib>\nusing namespace metal;\nstruct V { float4 p [[position]]; };\n"
        "vertex V main0(uint id [[vertex_id]]) { V o; float2 uv = float2((id << 1) & 2, id & 2); o.p = float4(uv * 2 - 1, 0, 1); return o; }\n"
        "vertex V main0_z(uint id [[vertex_id]]) { V o; float2 uv = float2((id << 1) & 2, id & 2); o.p = float4(uv * 2 - 1, 0.5, 1); return o; }\n";
    NSString *f_arg = @"#include <metal_stdlib>\nusing namespace metal;\nstruct Args { constant float4 *u0; };\n"
        "fragment float4 main0(constant Args &a [[buffer(0)]]) { return a.u0 ? a.u0[0] : float4(1, 0, 0, 1); }\n";
    NSString *v_meta = [NSString stringWithFormat:
        @"#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_border_off [[function_constant(%d)]];\nstruct V { float4 p [[position]]; };\n"
        "vertex V main0(uint id [[vertex_id]]) { V o; o.p = float4(float(id & 1), float(id >> 1), is_function_constant_defined(dm_border_off) && dm_border_off ? 0.25 : 0.0, 1); return o; }\n",
        DMSH_BORDER_FC];
    NSString *f_meta = [NSString stringWithFormat:
        @"#include <metal_stdlib>\nusing namespace metal;\nconstant uint dm_bz_fc [[function_constant(%d)]];\nconstant uint dm_rop_fc [[function_constant(%d)]];\n"
        "constant bool dm_pool_mark_off [[function_constant(%d)]];\nconstant bool dm_sparse_off [[function_constant(%d)]];\n"
        "fragment float4 main0() { return float4(is_function_constant_defined(dm_bz_fc) ? 1 : 0, is_function_constant_defined(dm_rop_fc) ? 1 : 0, "
        "(is_function_constant_defined(dm_pool_mark_off) && dm_pool_mark_off) ? 1 : 0, (is_function_constant_defined(dm_sparse_off) && dm_sparse_off) ? 1 : 0); }\n",
        DMSH_BLEND_ZERO_FC, DMSH_BLEND_ROUND_FC, DMSH_POOL_MARK_FC, DMSH_SPARSE_OFF_FC];

    if (compile_lib(msl, @"v_c1_b", v_c1) || compile_lib(msl, @"f_arg_b", f_arg) ||
        compile_lib(msl, @"v_meta_b", v_meta) || compile_lib(msl, @"f_meta_b", f_meta)) {
        printf("t_shader_lru: no Metal compiler (xcrun metal), skipped\n");
        return 0;
    }
    put_file([msl stringByAppendingPathComponent:@"v_c1_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\",\"entry_z\":\"main0_z\",\"vertex_inputs\":[]}", DMSH_CHAIN]);
    put_file([msl stringByAppendingPathComponent:@"f_arg_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[{\"kind\":\"%@\",\"reg\":0,\"arg_id\":0,\"fixed\":16,\"msl_name\":\"u0\",\"msl_type\":\"constant float4 *\"}],\"entry\":\"main0\"}", DMSH_CHAIN, @DMSH_KIND_CBUF]);
    put_file([msl stringByAppendingPathComponent:@"v_meta_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\",\"vertex_inputs\":[]}", DMSH_CHAIN]);
    put_file([msl stringByAppendingPathComponent:@"f_meta_b.json"],
             [NSString stringWithFormat:@"{\"chain\":\"%s\",\"route\":\"B\",\"bindings\":[],\"entry\":\"main0\"}", DMSH_CHAIN]);
    put_file([tables stringByAppendingPathComponent:@"shader_map.tsv"], @"package\tindex\tstage\tdm_ctl_sha16\tsource\n");

    setenv("DM_NVN_SHMAP", [tables stringByAppendingPathComponent:@"shader_map.tsv"].UTF8String, 1);
    setenv("DM_MSL_DIR", [root stringByAppendingPathComponent:@"msl"].UTF8String, 1);
    setenv("DM_PSO_ARCHIVE", [root stringByAppendingPathComponent:@"archive"].UTF8String, 1);
    setenv("DM_PSO_MANIFEST", "off", 1);
    mtl_init();
    shmap_load();

    test_c1_lazy_and_dedup(msl);
    test_warm_meta_parity(msl);
    test_lru_evict_rehydrate_and_encode_args(msl);
    test_side_fns_reset_and_rehydrate(msl);
    test_shared_fn_refcount_and_async_pin(msl);
    test_arch_lazy_lru(root, msl);
    test_msl_img_dontneed_guard();

    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_shader_lru: %d checks, %d failed\n", checks, failed);
    return failed ? 1 : 0;
} }
