// Pre-Apple10 LDTRAM fallback (GitHub issues #3102, #4199):
// Apple's Metal Feature Set Tables gate MSL 4.0's vertex_value<T> ("Access to pre-raster per-vertex values") on MTLGPUFamilyApple10 (M5 / A19+).
// Apple7-9 GPUs (M1-M4, A14-A18) compile vertex_value<T> silently without error but return garbage at runtime (verified on Apple M4 Pro / macOS 27.3
// across Metal 3, Metal 4, and offline metal-tt archives).
//
// On GPUs without MTLGPUFamilyApple10 (or when DM_NVN_PV_MESH=1 forces the fallback for A/B verification on Apple10+), any triangle/strip/fan/quad draw
// whose pixel shader reads Ampere LDTRAM per-vertex attributes (fs->rf.pv_mask != 0) runs as a single-pass Metal 3 mesh draw inside the game's own render pass:
//   - Mesh stage: <vs>_bm.metallib (`dm_pvm` / `dm_pvm_z`, dmsh_pvm.py) runs the vertex shader once per triangle corner (3 * P threads for P triangles/group),
//     pulls streams via buffer 16 when needed, stages requested attributes through threadgroup uint4 memory, and emits them as per-primitive `dm_pv<L>_0/1/2`.
//   - Fragment stage: <fs>_bpv.metallib (MSL 3.2, dmsh_rewrite.per_vertex_prim) reads those exact flat per-primitive inputs at user(locn<64 + 3L + 0/1/2>).
//   - Indirect & multi-draw indirect-count draws: mdx_mask computes {groups_x, instances, 1} on the GPU at +32 beside the masked indirect record (zero CPU sync).
typedef struct { uint64_t ib, ind; uint32_t itype, prim, first, count; int32_t base_vertex; uint32_t base_instance, restart, ri; } pvm_block;   // dmsh_pvm.py dm_pv_draw
_Static_assert(sizeof(pvm_block) == 48, "pvm_block: dmsh_pvm.py dm_pv_draw's layout");

typedef struct {
    int on, miss;
    uint32_t prims, groups_x, instances;
    uint64_t ind_grid, mdx_cnt, ib_guest, ib_len, ib_pgen, ib_vgen;
    int mdx_i, ib_staged;   // ib_staged: tpl.ib is mdx_run_core's compacted copy of a sparse index buffer, not looked up again
    pvm_block tpl;   // draw descriptor template (written to arena in pv_mesh_encode, also reused by pv_mdx_next)
    __unsafe_unretained id<MTLFunction> mfn;
    __unsafe_unretained id<MTLRenderPipelineState> ps;
} pvm_state;
static pvm_state g_pvm;
static int g_pv_hw = -1;   // -1: uninitialized; 1: native vertex_value<T> (Apple10+); 0: mesh fallback (Apple7-9)
static os_unfair_lock g_pvm_lock = OS_UNFAIR_LOCK_INIT;
static nvn_hmap g_pso_pvm = {.klen = sizeof(pso_key)};
static uint64_t g_pvm_draws, g_pvm_ind_draws, g_pvm_fast;

static int pv_hw(void) {
    if (__builtin_expect(g_pv_hw >= 0, 1)) return g_pv_hw;
    const char *e = getenv("DM_NVN_PV_MESH");
    if (e && !strcmp(e, "1")) {
        g_pv_hw = 0;
        MLOG("LDTRAM per-vertex attributes: mesh-shader fallback forced on (DM_NVN_PV_MESH=1)");
    } else if (e && !strcmp(e, "0")) {
        g_pv_hw = 1;
        MLOG("LDTRAM per-vertex attributes: native vertex_value<T> forced on (DM_NVN_PV_MESH=0)");
    } else {
        g_pv_hw = g_dev ? ([g_dev supportsFamily:MTLGPUFamilyApple10] ? 1 : 0) : 1;
        if (!g_pv_hw) MLOG("LDTRAM per-vertex attributes: GPU lacks MTLGPUFamilyApple10 (vertex_value<T>); using single-pass mesh fallback");
    }
    return g_pv_hw;
}

static int pvm_prim_ok(int prim) { return prim == 4 || prim == 5 || prim == 6 || prim == 7; }

static uint32_t pvm_nprims(int prim, uint32_t count) {
    if (prim == 4) return count / 3u;
    if (prim == 5 || prim == 6) return count >= 2u ? count - 2u : 0u;
    if (prim == 7) return (count / 4u) * 2u;
    return 0u;
}

// Lazily load <key>_bpv.metallib (pre-per_vertex MSL 3.2 fragment library) for an LDTRAM pixel shader.
static id<MTLLibrary> pv_fs_lib(NvShader *fs) {
    if (!fs || !fs->rf.pv_mask) return nil;
    os_unfair_lock_lock(&g_pvm_lock);
    if (!fs->pv_lib_state) {
        fs->pv_lib_state = 2;
        size_t kl = strlen(fs->key);
        NSString *path = [NSString stringWithFormat:@"%@/%.*s_bpv.metallib", msl_dir_at(fs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), fs->key];
        NSError *e = nil;
        id<MTLLibrary> lib = lib_from_file(path, &e);
        if (lib) { fs->pv_lib = lib; fs->pv_lib_state = 1; }
        else { static _Atomic int n; if (n++ < 8) MLOG("[RED] pre-Apple10 per-vertex fragment library of %s not usable (%s)", fs->key, e ? e.localizedDescription.UTF8String : "missing _bpv.metallib"); }
    }
    id<MTLLibrary> lib = fs->pv_lib_state == 1 ? fs->pv_lib : nil;
    os_unfair_lock_unlock(&g_pvm_lock);
    return lib;
}

static id<MTLFunction> pv_fs_fn(const pso_key *k, NvShader *fs, MTLRenderPipelineDescriptor *d) {
    id<MTLLibrary> lib = pv_fs_lib(fs);
    if (!lib) return nil;
    NSError *e = nil;
    if (d.fragmentFunction == fs->early_fn && fs->early_fn) {
        id<MTLFunction> ef = fn_load(lib, @"main0_early", &e);
        if (ef) return ef;
    }
    if (fs->u_name && d.fragmentFunction != fs->fn) {
        uint32_t cls = 0, targets = 0;
        for (int i = 0; i < 8; i++) if (k->cfmt[i]) targets |= 1u << i;
        int dual = !k->logic && fs->rf.color_known && (fs->rf.color_mask & 2) && pso_reads_src1(k, 0);
        int need = dual ? 0 : pso_cls(k, fs, &cls), lo = k->logic && fs->u_logic, du = dual && fs->u_dual;
        int nd = !k->dfmt && fs->u_depth && !pso4_on();
        int at = k->atest && fs->u_alpha && (need || lo || du || nd);
        id<MTLFunction> tf = side_spec(lib, fs->u_name, cls, at, lo, du, nd, lo ? targets : 0, &e);
        if (tf && fn_args_match(fs, tf)) return tf;
    }
    id<MTLFunction> f = fn_load(lib, @"main0", &e);
    if (f && !fn_args_match(fs, f)) {
        static _Atomic int n; if (n++ < 8) MLOG("[RED] pre-Apple10 per-vertex fragment library of %s: argument buffer differs from base", fs->key);
        return nil;
    }
    return f;
}

// Lazily load <key>_bm.metallib (`dm_pvm` / `dm_pvm_z`) for a vertex shader paired with an LDTRAM pixel shader.
static id<MTLFunction> pv_vs_fn(NvShader *vs) {
    if (!vs || !vs->rf.pvm_prims) return nil;
    int want_z = vs->fn && [vs->fn.name isEqualToString:@"main0_z"];
    os_unfair_lock_lock(&g_pvm_lock);
    if (!vs->pvm_state || vs->pvm_z != want_z) {
        vs->pvm_state = 2; vs->pvm_z = want_z;
        id<MTLLibrary> lib = vs->pvm_lib;
        NSError *e = nil;
        if (!lib) {
            size_t kl = strlen(vs->key);
            NSString *path = [NSString stringWithFormat:@"%@/%.*s_bm.metallib", msl_dir_at(vs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), vs->key];
            lib = lib_from_file(path, &e);
            if (lib) vs->pvm_lib = lib;
        }
        NSString *name = want_z ? @"dm_pvm_z" : @"dm_pvm";
        id<MTLFunction> f = lib ? fn_load(lib, name, &e) : nil;
        if (!f && lib && want_z) f = fn_load(lib, @"dm_pvm", &e);
        const char *why = !lib ? "no _bm.metallib" : !f ? "no dm_pvm entry" : NULL;
        if (f && vs->rf.nb && [f newArgumentEncoderWithBufferIndex:vs->rf.abi].encodedLength != vs->arg_len) {
            why = "argument buffer differs from base library"; f = nil;
        }
        if (f) { vs->pvm_fn = f; vs->pvm_state = 1; }
        else { static _Atomic int n; if (n++ < 8) MLOG("[RED] pre-Apple10 per-vertex mesh library of %s not usable (%s%s%s)", vs->key, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); }
    }
    id<MTLFunction> f = vs->pvm_state == 1 ? vs->pvm_fn : nil;
    os_unfair_lock_unlock(&g_pvm_lock);
    return f;
}

// Whole Metal 4 mesh descriptor (never specialized from an unspecialized base: #3274 / #3275).
static MTL4MeshRenderPipelineDescriptor *pv_mesh_desc4(MTLRenderPipelineDescriptor *d, id<MTLFunction> mfn, uint32_t prims, id<MTLFunction> ffn, uint64_t off, uint32_t sb_m, uint32_t sb_f) {
    MTL4FunctionDescriptor *mf = fn4_of_b_sb(mfn, off & FN_OFF_MASK, sb_m), *f4 = fn4_of_b_sb(ffn, off, sb_f);
    if (!mf || !f4) return nil;
    MTL4MeshRenderPipelineDescriptor *m = [MTL4MeshRenderPipelineDescriptor new];
    m.meshFunctionDescriptor = mf; m.fragmentFunctionDescriptor = f4;
    m.maxTotalThreadsPerMeshThreadgroup = 3u * prims;
    m.rasterSampleCount = d.rasterSampleCount;
    m.alphaToCoverageState = d.alphaToCoverageEnabled ? MTL4AlphaToCoverageStateEnabled : MTL4AlphaToCoverageStateDisabled;
    for (int i = 0; i < 8; i++) pso_col4(m.colorAttachments[i], d.colorAttachments[i]);
    return m;
}

static id<MTLRenderPipelineState> pv_mesh_build(const pso_key *k, NvShader *vs, NvShader *fs, id<MTLFunction> mfn, NSError **error) {
    MTLRenderPipelineDescriptor *d = pso_desc(k, vs, fs, nil, 0);
    if (!pso_desc_formats_valid(d, NULL, NULL)) return nil;
    if (pso_desc_has_src1_mrt(d)) {
        if (error) *error = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:3 userInfo:@{NSLocalizedDescriptionKey: @"dual-source blending with multiple render targets is unsupported on mesh pipelines"}];
        return nil;
    }
    id<MTLFunction> ffn = pv_fs_fn(k, fs, d);
    if (!ffn) return nil;
    uint32_t prims = vs->rf.pvm_prims;
    pso4_init();
    uint64_t off = pso_off(k, fs, 0);
    uint32_t sb_m = sb_mask_for(vs, k->sb_checked), sb_f = sb_mask_for(fs, k->sb_checked);
    MTL4MeshRenderPipelineDescriptor *m4 = g_comp4 ? pv_mesh_desc4(d, mfn, prims, ffn, off, sb_m, sb_f) : nil;
    if (m4) {
        int from_run = 0; MTL4PipelineDescriptor *fb_used = nil;
        id<MTLRenderPipelineState> ps = arch_lookup_sparse_ex(m4, 0, &from_run, NULL, &fb_used);
        if (ps) {
            if (from_run && g_compact_enabled && atomic_load(&g_warm_running)) arch_harvest(fb_used ?: m4, 1);
            return ps;
        }
    }
    MTL4FunctionDescriptor *mfd = (off & FN_OFF_SPARSE) ? fn4_of_b_sb(mfn, off & FN_OFF_MASK, sb_m) : nil;
    MTL4FunctionDescriptor *ffd = (off & FN_OFF_SPARSE) ? fn4_of_b_sb(ffn, off, sb_f) : nil;
    int has_sp = fd_sparse_off_true(mfd) || fd_sparse_off_true(ffd);
    MTL4MeshRenderPipelineDescriptor *m4_fb = m4 ? (MTL4MeshRenderPipelineDescriptor *)mtl4_desc_sparse_off_false(m4) : nil;
    id<MTLRenderPipelineState> (^build_dev)(uint64_t, NSError **) = ^id<MTLRenderPipelineState>(uint64_t o, NSError **err) {
        MTLMeshRenderPipelineDescriptor *m = [MTLMeshRenderPipelineDescriptor new];
        m.meshFunction = fn_dev_b_sb(mfn, o & FN_OFF_MASK, sb_m);
        m.fragmentFunction = fn_dev_b_sb(ffn, o, sb_f);
        m.maxTotalThreadsPerMeshThreadgroup = 3u * prims;
        m.rasterSampleCount = d.rasterSampleCount;
        m.alphaToCoverageEnabled = d.alphaToCoverageEnabled;
        for (int i = 0; i < 8; i++) m.colorAttachments[i] = d.colorAttachments[i];
        m.depthAttachmentPixelFormat = d.depthAttachmentPixelFormat;
        m.stencilAttachmentPixelFormat = d.stencilAttachmentPixelFormat;
        return dev_mps(m, err);
    };
    if (has_sp && sparse_stage_known_bad(nil, mfd, ffd)) {
        id<MTLRenderPipelineState> ps = build_dev(off & ~(uint64_t)FN_OFF_SPARSE, error);
        if (ps && m4) arch_harvest(m4_fb ?: m4, 0);
        return ps;
    }
    NSError *e1 = nil;
    id<MTLRenderPipelineState> ps = build_dev(off, &e1);
    if (!ps && has_sp && err_compiler_died(e1)) {
        NSError *e2 = nil;
        ps = build_dev(off & ~(uint64_t)FN_OFF_SPARSE, &e2);
        if (ps) {
            sparse_stage_mark_bad(nil, mfd, ffd);
            if (m4) arch_harvest(m4_fb ?: m4, 0);
            return ps;
        }
        if (error) *error = e2 ?: e1;
        return nil;
    }
    if (error && e1) *error = e1;
    if (ps && m4) arch_harvest(m4, 0);
    return ps;
}

static id<MTLRenderPipelineState> pv_mesh_pso(NvProg *pr) {
    NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    id<MTLFunction> mfn = g_pvm.mfn;
    if (!vs || !fs || !mfn) return nil;
    pso_key k; pso_key_fill(&k, vs, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, 0);
    memset(k.attr, 0, sizeof k.attr); memset(k.attr_hi, 0, sizeof k.attr_hi); memset(k.stream, 0, sizeof k.stream);
    k.fsfn = (__bridge void *)mfn;
    static pso_key last_k; static __unsafe_unretained id<MTLRenderPipelineState> last_ps;
    if (last_ps && !memcmp(&k, &last_k, sizeof k)) return g_pvm.ps = last_ps;
    os_unfair_lock_lock(&g_pvm_lock);
    id ps = hm_get_id(&g_pso_pvm, &k);
    os_unfair_lock_unlock(&g_pvm_lock);
    if (ps) {
        if (ps == NSNull.null) return nil;
        last_k = k; last_ps = ps; return g_pvm.ps = ps;
    }
    NSError *e = nil; uint64_t t0 = bp_now();
    ps = pv_mesh_build(&k, vs, fs, mfn, &e);
    g_bp_pso_n++; g_bp_pso_ns += bp_now() - t0;
    if (!ps) {
        MLOG("[RED] pre-Apple10 per-vertex mesh pipeline failed (vertex %s fragment %s): %s", vs->key, fs->key, e ? e.localizedDescription.UTF8String : "unknown");
        os_unfair_lock_lock(&g_pvm_lock); hm_put_id(&g_pso_pvm, &k, NSNull.null); os_unfair_lock_unlock(&g_pvm_lock);
        return nil;
    }
    os_unfair_lock_lock(&g_pvm_lock); hm_put_id(&g_pso_pvm, &k, ps); os_unfair_lock_unlock(&g_pvm_lock);
    last_k = k; last_ps = ps;
    return g_pvm.ps = ps;
}

static int pv_mesh_wanted(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    if (pv_hw() || !pr || !pr->sh[0] || !pr->sh[1] || !pr->sh[1]->rf.pv_mask) return 0;
    if (pr->sh[2] || pr->sh[3] || pr->sh[4] || S.rast_discard || S.tf_on) return 0;
    int prim = dw ? dw->prim : di->prim;
    return pvm_prim_ok(prim) || prim == 8;
}

// High bits packed into mdx.metal's `words` for GPU-driven indirect pv_mesh draws (0 when not a pv_mesh draw).
// Takes per-stage bindings (matching S.bst[5]) so mdx_run_ex lookahead works for both combined and separate VS/FS program bindings.
static uint32_t pv_mdx_extra_bst(const prog_t *const bst[5], const p_draw *dw, const p_draw_idx *di) {
    if (pv_hw() || !bst[0] || !bst[1] || S.rast_discard || S.tf_on) return 0;
    int prim = dw ? dw->prim : di->prim;
    if (!pvm_prim_ok(prim)) return 0;
    __unsafe_unretained NvProg *pv = PROG_GET(bst[0]);
    __unsafe_unretained NvProg *pf = bst[1] == bst[0] ? pv : PROG_GET(bst[1]);
    NvShader *vs = pv ? pv->sh[0] : nil, *fs = pf ? pf->sh[1] : nil;
    if (!vs || !fs || !fs->rf.pv_mask || !vs->rf.pvm_prims || (fs->rf.pv_mask & ~vs->rf.pvm_mask)) return 0;
    for (int st = 2; st < 5; st++) if (bst[st]) {
        __unsafe_unretained NvProg *ps = bst[st] == bst[0] ? pv : bst[st] == bst[1] ? pf : PROG_GET(bst[st]);
        if (ps && ps->sh[st]) return 0;
    }
    int no_cnt = (dw ? dw->mdi_cnt : di->mdi_cnt) == 0;
    return ((uint32_t)prim << 4) | ((uint32_t)vs->rf.pvm_prims << 8) | (no_cnt ? 8u : 0u);
}

// Fast multi-draw chaining for consecutive indirect-count pv_mesh draws in the same open pass.
static struct { const uint8_t *next; const void *enc; uint64_t cnt, pass, ibuf, pgen, vgen; int i; uint32_t prims, words; pvm_block tpl; } g_pvm_mdxc;

static int pv_mdx_next(const p_draw *dw, const p_draw_idx *di) {
    uint64_t cnt = dw ? dw->mdi_cnt : di->mdi_cnt; int i = dw ? dw->mdi_i : di->mdi_i;
    int prim = dw ? dw->prim : di->prim;
    uint32_t isz = di ? (1u << di->itype) : 0u;
    uint64_t ibuf = di ? di->ibuf : 0;
    if (!g_pvm_mdxc.next || g_pvm_mdxc.next != g_exec_cur || !g_enc || g_pvm_mdxc.enc != (__bridge const void *)g_enc
        || g_pvm_mdxc.pass != g_stat_pass || g_pvm_mdxc.cnt != cnt || g_pvm_mdxc.i + 1 != i
        || g_pvm_mdxc.tpl.prim != (uint32_t)prim || g_pvm_mdxc.tpl.itype != isz || g_pvm_mdxc.ibuf != ibuf
        || (ibuf && (g_pvm_mdxc.pgen != pool_gen_cur() || g_pvm_mdxc.vgen != atomic_load_explicit(&g_vbuf_gen, memory_order_acquire)))
        || passdump()) return 0;
    uint64_t out = 0, sib_ig = 0;
    int sp = di && di->itype >= 1 && ib_is_sparse(ibuf);
    if (g_mdx_range_out && g_mdx_range_words == g_pvm_mdxc.words) {
        out = g_mdx_range_out;
        sib_ig = g_mdx_range_ib_gpu;
    } else if (!mdx_find_sib(dw ? dw->ind : di->ind, cnt, g_pvm_mdxc.words, i, sp ? ibuf : 0, sp ? (uint8_t)di->itype : 0, &out, &sib_ig, NULL) || !out) return 0;
    if (sp && sib_ig != g_pvm_mdxc.tpl.ib) return 0;
    pvm_block blk = g_pvm_mdxc.tpl; blk.ind = out;
    __unsafe_unretained id<MTLBuffer> bb; arena_at at = arena_take_u(sizeof blk, &bb); (void)bb;
    memcpy(at.cpu, &blk, sizeof blk);
    enc_r_vbuf(g_enc, DMSH_PVM_DRAW_SLOT, at.gpu);
    za_check(out + 32, "indirect mesh draw record", -1);
    [g_enc drawMeshThreadgroupsWithIndirectBuffer:out + 32 threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(3u * g_pvm_mdxc.prims, 1, 1)];
    g_stat_draw++; g_ua_rp_bar = g_fb_bar; g_pvm_draws++; g_pvm_ind_draws++; g_pvm_fast++;
    g_pvm_mdxc.next = g_mdx_range ? g_exec_cur : g_exec_next; g_pvm_mdxc.i = i;
    return 1;
}

// Fast range encoding for OP_MULTI_DRAW pv_mesh draws masked into contiguous 48-byte-spaced records at og (mdx_mask_range / sib_plan_range).
static void pv_mdx_draw_range(uint64_t og, uint32_t n) {
    pvm_block blk = g_pvm_mdxc.tpl;
    __unsafe_unretained id<MTLBuffer> bb; arena_at at = arena_take_u((size_t)(n - 1) * sizeof blk, &bb); (void)bb;
    MTLSize tm = MTLSizeMake(3u * g_pvm_mdxc.prims, 1, 1);
    for (uint32_t i = 1; i < n; i++) {
        blk.ind = og + 48ull * i;
        memcpy(at.cpu + (size_t)(i - 1) * sizeof blk, &blk, sizeof blk);
        enc_r_vbuf(g_enc, DMSH_PVM_DRAW_SLOT, at.gpu + (uint64_t)(i - 1) * sizeof blk);
        za_check(blk.ind + 32, "indirect mesh draw record", -1);
        [g_enc drawMeshThreadgroupsWithIndirectBuffer:blk.ind + 32 threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:tm];
    }
    g_stat_draw += n - 1; g_ua_rp_bar = g_fb_bar; g_pvm_draws += n - 1; g_pvm_ind_draws += n - 1; g_pvm_fast += n - 1;
}

// 1: handled (drawn or empty); 0: fell through (caller logs / draws natively)
static int pv_mesh_draw(NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    static int red;
    #define PVM_NO(why) do { if (red++ < 8) MLOG("[RED] pre-Apple10 LDTRAM fallback (vertex %s fragment %s) unavailable: %s", vs->key, fs->key, why); return 0; } while (0)
    if (!vs->rf.pvm_prims) PVM_NO("vertex shader has no _bm mesh library (rebuild shaders)");
    if (fs->rf.pv_mask & ~vs->rf.pvm_mask) PVM_NO("vertex shader _bm does not cover all LDTRAM locations");
    id<MTLFunction> mfn = pv_vs_fn(vs);
    if (!mfn) PVM_NO("failed to load _bm mesh entry");
    if (di && (di->itype < 0 || di->itype > 2)) PVM_NO("unsupported index type");
    uint32_t P = vs->rf.pvm_prims;
    int prim = dw ? dw->prim : di->prim;
    uint32_t isz = di ? (1u << di->itype) : 0u;
    int restart = di && S.restart.on && (uint64_t)S.restart.index < (1ull << (8u * isz));
    // Indexed triangle strip with primitive restart needs strip-parity reset at restarts: split on CPU when direct and host-readable.
    if (di && prim == 5 && restart && !di->ind && !di->mdi_cnt && di->count > 0) {
        if (g_nubd) ubd_land();
        const uint8_t *raw = index_cpu_view_(di, 1);
        if (raw && tri_restart_present(di, raw, (int)isz, S.restart.index)) {
            // Re-run each restart-free sub-strip cleanly through pv_mesh_draw with restart off
            const uint32_t ri_val = S.restart.index;
            int save_r = S.restart.on; S.restart.on = 0;
            int run0 = 0;
            for (int k = 0; k <= di->count; k++) {
                uint32_t v = k < di->count ? (isz == 1 ? raw[k] : isz == 2 ? ((const uint16_t *)raw)[k] : ((const uint32_t *)raw)[k]) : ri_val;
                if (v == ri_val) {
                    if (k - run0 >= 3) { p_draw_idx sub = *di; sub.ibuf = di->ibuf + (uint64_t)run0 * isz; sub.count = k - run0; pv_mesh_draw(pr, NULL, &sub); }
                    run0 = k + 1;
                }
            }
            S.restart.on = save_r;
            return 1;
        }
    }
    if (g_enc && g_rp.vbar) rp_end();   // an in-pass vertex barrier does not order mesh stages
    uint64_t ia = dw ? dw->ind : di->ind;
    uint64_t mdx_cnt = dw ? dw->mdi_cnt : di->mdi_cnt;
    uint32_t extra = ((uint32_t)prim << 4) | (P << 8) | (mdx_cnt ? 0u : 8u);
    if (ia && mdx_cnt && pv_mdx_next(dw, di)) return 1;
    g_pvm_mdxc.next = NULL;

    uint32_t draw_cnt = (uint32_t)(dw ? dw->count : di->count);
    uint64_t ib_gpu = 0, ib_guest = di ? di->ibuf : 0, ib_len = 0, ib_pgen = 0, ib_vgen = 0;
    int strip = prim == 8;
    if (strip) {
        // The mesh shader accepts triangle lists. It needs the exact group
        // count here, so finish pending index writes before CPU assembly.
        const uint8_t *src = NULL;
        if (di) {
            uint64_t bytes = (uint64_t)di->count << di->itype;
            if (!di->ibuf || bytes > UINT64_MAX - di->ibuf) PVM_NO("quad strip index address out of range");
            sub_haz_span(di->ibuf, bytes, SUB_HAZ_BUF_READ | SUB_HAZ_SPARSE);
            src = index_cpu_view_(di, 1);
            if (!src) {
                int drained = 0;
                if (geo_index_wait(di->ibuf, bytes) && !geo_sync_cpu(&drained))
                    PVM_NO("quad strip indices still pending");
                if (!nvn_host_readable(di->ibuf, bytes))
                    PVM_NO("quad strip indices not host-readable");
                src = (const uint8_t *)(uintptr_t)di->ibuf;
            }
        }
        draw_cnt = quad_strip_expand_cpu(dw, di, src, &ib_gpu);
        ib_guest = 0; isz = 4; prim = 4; restart = 0;
    }
    uint32_t groups_x = 0, instances = 0;
    if (!ia) {
        uint32_t nprims = pvm_nprims(prim, draw_cnt);
        instances = (uint32_t)(dw ? dw->instances : di->instances);
        if (strip && !instances) instances = 1;
        if (!nprims || !instances) return 1;
        groups_x = (nprims + P - 1u) / P;
    }
    if (__builtin_expect(atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed) != 0, 0)) big_prepare_draw(pr, di);

    if (di && !strip) {
        if (ia) {
            // Indirect indexed draw: firstIndex/count live on GPU, so resolve with MTL_LEN_UNKNOWN (matching draw_issue)
            // to build a contiguous sparse REACH_SPAN or promote a chunked big pool instead of clamping to one segment/chunk.
            ib_len = MTL_LEN_UNKNOWN;
            if (!ib_gpu_addr_why(di->ibuf, MTL_LEN_UNKNOWN, &ib_gpu, NULL, "indirect index buffer") && !(di->itype >= 1 && ib_is_sparse(di->ibuf))) PVM_NO("indirect index buffer not in GPU memory");
        } else {
            ib_len = (uint64_t)di->count * isz;
            if (!ib_gpu_addr(di->ibuf, ib_len, &ib_gpu, NULL)) PVM_NO("index buffer not in GPU memory");
        }
        ib_pgen = pool_gen_cur();
        ib_vgen = atomic_load_explicit(&g_vbuf_gen, memory_order_acquire);
    }
    pvm_block blk = {
        .ib = ib_gpu,
        .ind = 0,
        .itype = isz,
        .prim = (uint32_t)prim,
        .first = dw && !strip ? (uint32_t)dw->first : 0u,
        .count = draw_cnt,
        .base_vertex = di ? di->base_vertex : strip ? dw->first : 0,
        .base_instance = (uint32_t)(dw ? dw->base_instance : di->base_instance),
        .restart = (uint32_t)restart,
        .ri = restart ? S.restart.index : 0u,
    };
    uint64_t ind_grid = 0; int ib_staged = 0;
    if (ia) {
        uint64_t key_cnt = mdx_cnt ? mdx_cnt : ia;
        uint32_t words = (dw ? 4u : 5u) | extra;
        int mi = dw ? dw->mdi_i : di->mdi_i;
        // A sparse index buffer past its first Metal buffer: draw from the indices mdx_run_core compacts (sib_plan / sib_plan_range), as native draws do
        int sp = di && !strip && di->itype >= 1 && ib_is_sparse(di->ibuf);
        uint64_t kb = sp ? di->ibuf : 0, out = 0, sib_ig = 0; uint8_t kt = sp ? (uint8_t)di->itype : 0;
        if (g_mdx_range_out && g_mdx_range_words == words) {
            out = g_mdx_range_out;
            sib_ig = g_mdx_range_ib_gpu;
        } else if (!mdx_find_sib(ia, key_cnt, words, mi, kb, kt, &out, &sib_ig, NULL)) {
            out = mdx_run_ex(dw, di, extra);
            if (out) mdx_find_sib(ia, key_cnt, words, mi, kb, kt, &out, &sib_ig, NULL);
        }
        if (!out) {
            if (mdx_cnt && !mdi_live(mdx_cnt, mi)) return 1;
            PVM_NO("indirect draw arguments not in GPU memory");
        }
        if (sp) {
            if (!sib_ig) PVM_NO("sparse index buffer not compacted");
            blk.ib = sib_ig; ib_staged = 1;
        }
        blk.ind = out;
        ind_grid = out + 32;
    }
    g_pvm = (pvm_state){
        .on = 1, .prims = P, .groups_x = groups_x, .instances = instances,
        .ind_grid = ind_grid, .mdx_cnt = mdx_cnt, .ib_guest = ib_guest, .ib_len = ib_len, .ib_pgen = ib_pgen, .ib_vgen = ib_vgen,
        .mdx_i = dw ? dw->mdi_i : di->mdi_i, .ib_staged = ib_staged, .tpl = blk, .mfn = mfn,
    };
    draw(dw, di);
    int miss = g_pvm.miss;
    memset(&g_pvm, 0, sizeof g_pvm);
    if (miss) PVM_NO("mesh pipeline unavailable");
    g_pvm_draws++; if (ia) g_pvm_ind_draws++;
    static int once;
    if (once++ < 3) MLOG("pre-Apple10 LDTRAM mesh fallback: vertex %s fragment %s (P=%u, prim=%d%s%s)", vs->key, fs->key, P, prim, di ? ", indexed" : "", ia ? ", indirect" : "");
    return 1;
    #undef PVM_NO
}

static void pv_mesh_encode(id<MTLRenderCommandEncoder> en_) {
    id<MTL4RenderCommandEncoder> en = (id<MTL4RenderCommandEncoder>)en_;
    uint64_t cur_pgen = pool_gen_cur(), cur_vgen = atomic_load_explicit(&g_vbuf_gen, memory_order_acquire);
    if (g_pvm.ib_guest && (cur_pgen != g_pvm.ib_pgen || cur_vgen != g_pvm.ib_vgen)) {
        if (g_pvm.ib_staged) {
            g_pvm.ib_pgen = cur_pgen;
            g_pvm.ib_vgen = cur_vgen;
        } else {
            uint64_t ib_gpu = 0;
            if (ib_gpu_addr_why(g_pvm.ib_guest, g_pvm.ib_len, &ib_gpu, NULL, g_pvm.ib_len == MTL_LEN_UNKNOWN ? "indirect index buffer" : NULL)) {
                g_pvm.tpl.ib = ib_gpu;
                g_pvm.ib_pgen = cur_pgen;
                g_pvm.ib_vgen = cur_vgen;
            }
        }
    }
    __unsafe_unretained id<MTLBuffer> bb; arena_at at = arena_take_u(sizeof g_pvm.tpl, &bb); (void)bb;
    memcpy(at.cpu, &g_pvm.tpl, sizeof g_pvm.tpl);
    enc_r_mesh_table(en);
    enc_r_vbuf(en, DMSH_PVM_DRAW_SLOT, at.gpu);
    MTLSize tm = MTLSizeMake(3u * g_pvm.prims, 1, 1);
    if (g_pvm.ind_grid) {
        za_check(g_pvm.ind_grid, "indirect mesh draw record", -1);
        [en drawMeshThreadgroupsWithIndirectBuffer:g_pvm.ind_grid threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:tm];
        if (g_pvm.mdx_cnt) {
            const uint8_t *next = g_mdx_range ? g_exec_cur : g_exec_next;
            uint32_t words = (g_pvm.tpl.itype ? 5u : 4u) | (g_pvm.tpl.prim << 4) | (g_pvm.prims << 8);
            g_pvm_mdxc = !next ? (typeof(g_pvm_mdxc)){0} : (typeof(g_pvm_mdxc)){next, (__bridge const void *)en, g_pvm.mdx_cnt, g_stat_pass, g_pvm.ib_guest, g_pvm.ib_pgen, g_pvm.ib_vgen, g_pvm.mdx_i, g_pvm.prims, words, g_pvm.tpl};
        }
    } else {
        [en drawMeshThreadgroups:MTLSizeMake(g_pvm.groups_x, g_pvm.instances, 1) threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:tm];
    }
}
