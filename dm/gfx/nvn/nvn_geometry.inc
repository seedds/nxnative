// General geometry replay: native VS capture -> GS compute -> ordered index
// compaction -> ordinary rendering. Included after the resource/pipeline helpers.
static __unsafe_unretained NvProg *g_geo_program;
static uint64_t g_geo_indices, g_geo_index_bytes, g_geo_args;
static const p_draw *g_geo_vrange;
static uint32_t g_geo_count;
static uint64_t g_geo_hoisted, g_geo_hoist_runs;
static int geo_hoist_on(void) { static int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_GEO_HOIST"); on = !e || strcmp(e, "0"); } return on; }
static id<MTLComputePipelineState> g_geo_lean_k[3];
static void draw(const p_draw *dw, const p_draw_idx *di);
static uint32_t draw_color_writes(__unsafe_unretained NvProg *pr);
static void lc_land(void);
static void sub_cut(void);

static int geo_cmp_index(const void *a, const void *b) {
    uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b;
    return (x > y) - (x < y);
}
enum { GEO_CAPTURE_VERTICES = (256u << 20) / (144 * 4) };
enum { GEO_COMPACT_MIN = 1u << 20, GEO_COMPACT_RUNS = 64 };   // compact captures (nvn_geometry.h): what one must save, and how many capture draws it may take
// The capture span is already bounded by its scratch allocation. A bit per
// vertex gives the same ascending unique list without sorting every reference.
// Keep an in-place sort fallback for allocation failure or a wider caller.
// order may be changed; a short destination is never partially written.
static size_t geo_capture_unique(uint32_t *order, size_t count, int restart, uint32_t restart_index,
                                 uint32_t lo, uint64_t span, uint32_t *dst, size_t capacity) {
    if (!span || span > (uint64_t)UINT32_MAX + 1 - lo) return SIZE_MAX;
    for (size_t i = 0; i < count; i++) if (!(restart && order[i] == restart_index) &&
        (order[i] < lo || (uint64_t)order[i] - lo >= span)) return SIZE_MAX;
    size_t nw = (size_t)((span + 63) / 64), n = 0;
    uint64_t *bits = span <= GEO_CAPTURE_VERTICES ? calloc(nw, sizeof *bits) : NULL;
    if (bits) {
        for (size_t i = 0; i < count; i++) if (!(restart && order[i] == restart_index)) {
            uint32_t v = order[i] - lo; bits[v >> 6] |= 1ull << (v & 63);
        }
        for (size_t i = 0; i < nw; i++) n += (size_t)__builtin_popcountll(bits[i]);
        if (n <= capacity) for (size_t i = 0, k = 0; i < nw; i++) {
            uint64_t word = bits[i];
            while (word) { dst[k++] = lo + (uint32_t)(i * 64 + __builtin_ctzll(word)); word &= word - 1; }
        }
        free(bits);
    } else {
        size_t references = 0;
        for (size_t i = 0; i < count; i++) if (!(restart && order[i] == restart_index)) order[references++] = order[i];
        qsort(order, references, sizeof *order, geo_cmp_index);
        for (size_t i = 0; i < references; i++) if (!i || order[i] != order[i - 1]) n++;
        if (n <= capacity) for (size_t i = 0, k = 0; i < references; i++)
            if (!i || order[i] != order[i - 1]) dst[k++] = order[i];
    }
    return n <= capacity ? n : SIZE_MAX;
}
// Only CPU reads need a completed snapshot. Native vertex capture stays on the
// GPU and follows earlier writes through normal encoder ordering. Unknown or
// overflowing write sets always retain the conservative drain.
static int geo_cpu_hazard(uint64_t lo, uint64_t n) {
    if (!n) return 0;
    if (!lo || n > UINT64_MAX - lo) return 1;
    if (drw_valid()) return drw_hits(lo, n) || nvn_sparse_alias(lo, lo + n);   // drained in this submission: only later writes count
    if (g_sbw_over) return 1;
    return pend_hits(lo, n) || sbw_hits(lo, lo + n) || gw_live(lo, lo + n);
}
static int geo_conversion_hazard(NvShader *vs) {
    for (int v = 0; v < vs->rf.nv; v++) {
        int a = vs->rf.v[v].nvn;
        if (a >= S.nattr || !vconv_wanted(&vs->rf, v, NULL, 0)) continue;
        int st = S.attr[a].stream;
        if (st < 16 && S.vbuf[st].address && geo_cpu_hazard(S.vbuf[st].address, S.vbuf[st].size)) return 1;
    }
    return 0;
}
// GS output -> counts -> offsets/indirect args -> packed indices stay in one
// compute encoder. Each transition needs dispatch ordering and device-memory
// visibility; full queue barriers remain at the encoder's boundaries.
static void geo_pack_encode(id<MTL4ComputeCommandEncoder> ce, id<MTLComputePipelineState> __strong *pack, uint64_t job, uint32_t groups) {
    enc_c_args(ce, job, 0);
    for (int i = 0; i < 3; i++) {
        [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        enc_c_pso(ce, pack[i]);
        NSUInteger threads = i == 1 ? MIN((NSUInteger)256, pack[i].maxTotalThreadsPerThreadgroup) : 64;
        enc_c_dispatch(ce, i == 1 ? MTLSizeMake(1, 1, 1) : MTLSizeMake((groups + 63) / 64, 1, 1), MTLSizeMake(threads, 1, 1));
    }
}

// CPU primitive assembly may read static indices without draining unrelated GPU
// work. Unknown writes and both current/prior submission hazards retain the wait.
static int geo_index_wait(uint64_t address, uint64_t bytes) {
    static int always = -1;
    if (always < 0) { const char *e = getenv("DM_NVN_GEOMETRY_WAIT"); always = e && !strcmp(e, "always"); }
    if (always || !address || !bytes || bytes > (16ull << 20) || bytes > UINT64_MAX - address || g_pend_over) return 1;
    if (drw_valid()) return drw_hits_backing(address, bytes);
    return nvn_sparse_read_alias(address, address + bytes) || geo_cpu_hazard(address, bytes);
}

static id<MTLRenderPipelineState> geo_capture_pso(NvShader *vs) {
    pso_key k; static const uint32_t cf[8]; pso_key_fill(&k, vs, nil, cf, 0, 0, 1, 0); k.fsfn = GEO_MARK;
    id<MTLRenderPipelineState> ps = hm_get_id(&g_pso, &k);
    if (ps || hm_get_id(&g_pso_fail, &k)) return ps;
    NSError *e = nil;
    ps = pso_build_dev(pso_desc(&k, vs, nil, nil, 0), !k.border, &e);   // a vertex shader that samples declares the border corrections' constant: specialized, as every device pipeline's (fn_dev_b)
    if (ps) hm_put_id(&g_pso, &k, ps);
    else { hm_put_id(&g_pso_fail, &k, NSNull.null); MLOG("[RED] geometry vertex capture %s: %s", vs->key, e.localizedDescription.UTF8String); }
    return ps;
}
// One diagnostic snapshot through the same native vertex fetch as geometry
// capture. Refuse shaders with writes: observing them must not run their side
// effects twice. Records retain the documented 144-word geometry capture ABI.
static int g_vsdump_on = -1;
static __attribute__((noinline, cold)) void vertex_dump(__unsafe_unretained NvShader *vs, const p_draw *dw, const p_draw_idx *di) {
    static const char *key, *path; static int configured, captured, limit; static uint64_t frame;
    if (!configured) { key = getenv("DM_NVN_VSDUMP_KEY"); path = getenv("DM_NVN_VSDUMP");
        const char *f = getenv("DM_NVN_VSDUMP_FROM"), *n = getenv("DM_NVN_VSDUMP_MAX");
        frame = f ? strtoull(f,NULL,0) : 0; limit = n ? atoi(n) : key && !strcmp(key,"*") ? 256 : 1; configured = 1;
        g_vsdump_on = (key && path) ? 1 : 0; }
    int all = key && !strcmp(key,"*");
    if (captured >= limit || !key || !path || atomic_load(&g_cur_frame) < frame || !vs || (!all && strncmp(vs->key, key, 16)) || !vs->geo_fn ||
        (dw ? dw->ind || dw->mdi_cnt : di->ind || di->mdi_cnt) || S.rast_discard) return;
    for (int i = 0; i < vs->rf.nb; i++) if (vs->rf.b[i].rw) return;
    int count = dw ? dw->count : di->count, instances = dw ? dw->instances : di->instances;
    if (count <= 0 || instances > 1 || (di && (di->itype < 0 || di->itype > 2))) return;
    unsigned number = captured++; lc_land(); rp_flush(); mdi_wait();
    uint32_t lo = dw ? (uint32_t)dw->first : UINT32_MAX, hi = dw ? lo + count - 1 : 0;
    if (di) {
        int size = 1 << di->itype;
        if (!nvn_host_readable(di->ibuf, (uint64_t)count * size)) return;
        for (int i = 0; i < count; i++) { uint32_t n = 0; memcpy(&n, (void *)(uintptr_t)(di->ibuf + (uint64_t)i * size), size);
            if (S.restart.on && n == (S.restart.index & (size == 1 ? 255u : size == 2 ? 65535u : UINT32_MAX))) continue;
            lo = MIN(lo, n); hi = MAX(hi, n); }
        if (lo == UINT32_MAX || (int64_t)lo + di->base_vertex < 0 || (int64_t)hi + di->base_vertex > UINT32_MAX) return;
        lo += di->base_vertex; hi += di->base_vertex;
    }
    uint64_t span = (uint64_t)hi - lo + 1, bytes = span * 144 * 4;
    if (!span || bytes > (64u << 20)) return;
    id<MTLRenderPipelineState> ps = geo_capture_pso(vs); if (!ps) return;
    id<MTLBuffer> output; size_t offset = arena_alloc(bytes + 512, &output);
    uint64_t gpu = output.gpuAddress + offset;
    uint64_t info[4] = {gpu + 512, 0, (uint64_t)lo | span << 32, (uint32_t)(dw ? dw->base_instance : di->base_instance) | 1ull << 32};
    nvn_geo_capture gc = {info[0], 0, {(uint32_t)lo, (uint32_t)span, (uint32_t)info[3], 1}, GEO_CAPTURE_WORDS, {0}};
    for (int k = 0; k < GEO_CAPTURE_WORDS; k++) gc.slot[k] = (int16_t)k;   // every word, in order
    memcpy((uint8_t *)output.contents + offset, &gc, sizeof gc);
    p_draw range = {.first = (int32_t)lo, .count = (int32_t)span, .instances = 1, .base_instance = (int32_t)(info[3] & UINT32_MAX)};
    vbuf_prepare(&vs->rf, &range, NULL);   // the vertices the capture reads: streams it reads past get zeros there (vbuf_need)
    if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    MTL4RenderPassDescriptor *rd = [MTL4RenderPassDescriptor new]; rd.renderTargetWidth = rd.renderTargetHeight = rd.defaultRasterSampleCount = 1;
    id<MTL4RenderCommandEncoder> en = enc_r_begin(rd); enc_r_pso(en, ps);
    { int bad = bind_vbufs(en, &vs->rf, &range, NULL); if (bad >= 0) { RED_ONCE(158, "vertex stream %d's buffer %#llx is in no memory pool; draw skipped", bad, (unsigned long long)S.vbuf[bad].address); enc_r_end(en); return; } }
    vconv_bind(en, vs, 1, &range, NULL); args_dirty_all(); encode_args(en, vs, 0, 1); enc_r_vbuf(en, 13, gpu);
    enc_r_draw_instanced(en, MTLPrimitiveTypePoint, lo, span, 1, (uint32_t)info[3]); enc_r_end(en);
    mdi_wait();
    char filename[1200]; if (all) snprintf(filename,sizeof filename,"%s_%04u_%s.bin",path,number,vs->key); else strlcpy(filename,path,sizeof filename);
    FILE *f = fopen(filename, "wb"); if (f) { uint32_t header[4] = {lo, (uint32_t)span, all ? 4u : 144u, (uint32_t)info[3]}; fwrite(header, sizeof header, 1, f);
        if (all) for (uint64_t i=0;i<span;i++) fwrite((uint8_t *)output.contents + offset + 512 + i*144*4,1,16,f);
        else fwrite((uint8_t *)output.contents + offset + 512, 1, bytes, f); fclose(f); }
    MLOG("vertex dump %s: first %u, count %llu, %s", vs->key, lo, (unsigned long long)span, filename);
    args_dirty_all(); g_enc_pso = nil; g_enc_dss = nil; g_ed.ok = 0;
}
static void geo_draw(NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base);
// A draw whose capture would need more scratch than the bound, drawn as smaller draws in the hardware's order: one instance at a time, then runs of a list topology's primitives
// (points, lines, triangles, lines and triangles with adjacency), each with its own index range. The capture lays the vertices out by vertex number from the lowest index to the highest for
// every instance, and the geometry shader's output takes room per primitive: OCTOPATH TRAVELER II draws 129,032 triangles of one mesh through a cube shadow map's geometry shader in its
// first battle, which asked for more than the bound and was skipped. The index list is read once and cut into runs of at most GEO_RUN_PRIMS primitives whose index range takes at most
// GEO_RUN_SPAN of capture; the runs skip the GPU wait their draw would take (the outer draw waited already, and nothing in between writes index or vertex data). Halving the list at every
// level instead, each part reading its indices again and waiting for the GPU, made that one frame take 805 ms. Strips, fans and primitive restart cannot be cut that way.
// Each child retains its draw-wide primitive base; only the guest PrimitiveID adds it, while capture and output addresses remain local to that child.
// Returns 0 when the draw cannot be split (the caller reports it)
enum { GEO_RUN_PRIMS = 4096 }; static const uint64_t GEO_RUN_SPAN = 64ull << 20;
static int g_geo_split_depth;   // > 0 while geo_split draws its runs: they skip the GPU wait
static int geo_sync_cpu(int *drained) {
    if (*drained) return 1;
    mdi_wait();
    if (g_read_ev.signaledValue < g_read_v) return 0;
    memset(g_vconv, 0, sizeof g_vconv); *drained = 1;
    return 1;
}
// An indirect draw's arguments, read on the CPU once the GPU work that may write them is done (geo_sync_cpu), into the draw's copy: the count, the instances, the
// first vertex (an indexed draw: its first index, moved into the index address, and its base vertex) and the base instance; the copy is a direct draw afterwards.
// 1: read; 0: nothing to draw; -1: not readable or out of range (logged, as what). Used by the geometry and tessellation paths, which read their draws' vertices on the CPU
static int geo_indirect_args(p_draw *dw, p_draw_idx *di, int *drained, const char *what) {
    uint64_t ind = dw ? dw->ind : di->ind; size_t n = dw ? 16 : 20;
    if (geo_cpu_hazard(ind, n) && !geo_sync_cpu(drained)) return -1;
    uint32_t a[5] = {0};
    if (!nvn_host_readable(ind, n)) { MLOG("[RED] %s indirect arguments are not readable", what); return -1; }
    memcpy(a, (void *)(uintptr_t)ind, n);
    if (!a[0] || !a[1]) return 0;
    if (a[0] > INT32_MAX || a[1] > INT32_MAX) { MLOG("[RED] %s indirect draw exceeds the host count range", what); return -1; }
    if (dw) { dw->count = (int32_t)a[0]; dw->instances = (int32_t)a[1]; dw->first = (int32_t)a[2]; dw->base_instance = (int32_t)a[3]; dw->ind = 0; dw->mdi_cnt = 0; }
    else { di->count = (int32_t)a[0]; di->instances = (int32_t)a[1]; di->ibuf += (uint64_t)a[2] << di->itype; di->base_vertex = (int32_t)a[3]; di->base_instance = (int32_t)a[4]; di->ind = 0; di->mdi_cnt = 0; }
    return 1;
}
static int geo_split(NvProg *pr, const p_draw *dw, const p_draw_idx *di, int count, int instances, uint32_t first_instance, uint32_t primitive_base) {
    // geo_prep can pass a record in g_geo_run. Each recursive draw reuses that
    // job, so keep the original range independent of the child draw's record.
    const p_draw original_dw = dw ? *dw : (p_draw){0};
    const p_draw_idx original_di = di ? *di : (p_draw_idx){0};
    dw = dw ? &original_dw : NULL; di = di ? &original_di : NULL;
    int prim = dw ? dw->prim : di->prim, per = prim == 0 ? 1 : prim == 1 ? 2 : prim == 4 ? 3 : prim == 10 ? 4 : prim == 12 ? 6 : 0;
    if (!per || (di && S.restart.on) || count / per < 1) return 0;
    static uint64_t nsplit; if (nsplit++ < 4) MLOG("geometry draw above the scratch bound: drawn in parts (vertex %s, geometry %s, %d primitives, %d instances)",
                                                   pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[2] ? pr->sh[2]->key : "-", count / per, instances);
    p_draw a = dw ? *dw : (p_draw){0}; p_draw_idx b = di ? *di : (p_draw_idx){0};
    g_geo_split_depth++;
    if (instances > 1) {
        for (int i = 0; i < instances; i++) {
            if (dw) { a.instances = 1; a.base_instance = (int32_t)(first_instance + i); geo_draw(pr, &a, NULL, primitive_base); }
            else { b.instances = 1; b.base_instance = (int32_t)(first_instance + i); geo_draw(pr, NULL, &b, primitive_base); }
        }
        g_geo_split_depth--; return 1;
    }
    int np = count / per, isz = di ? 1 << di->itype : 0;
    for (int p0 = 0; p0 < np;) {
        int p1 = p0; uint32_t lo = UINT32_MAX, hi = 0;
        while (p1 < np && p1 - p0 < GEO_RUN_PRIMS) {   // extend the run while its index range fits
            uint32_t l = lo, h = hi;
            for (int k = 0; k < per; k++) {
                uint32_t v = (uint32_t)(p1 * per + k);
                if (di) { v = 0; memcpy(&v, (const uint8_t *)(uintptr_t)di->ibuf + (size_t)(p1 * per + k) * isz, isz); }
                l = MIN(l, v); h = MAX(h, v);
            }
            if (p1 > p0 && ((uint64_t)h - l + 1) * 144 * 4 > GEO_RUN_SPAN) break;
            lo = l; hi = h; p1++;
        }
        if (p0 == 0 && p1 == np) {   // one run is the whole draw: its own outputs are what exceed the bound, so halve it
            p1 = np / 2; if (!p1) { g_geo_split_depth--; return 0; }
        }
        if (dw) { a.first = dw->first + p0 * per; a.count = (p1 - p0) * per; geo_draw(pr, &a, NULL, primitive_base + (uint32_t)p0); }
        else { b.ibuf = di->ibuf + ((uint64_t)(p0 * per) << di->itype); b.count = (p1 - p0) * per; geo_draw(pr, NULL, &b, primitive_base + (uint32_t)p0); }
        p0 = p1;
    }
    g_geo_split_depth--;
    return 1;
}

static void geo_draw_(NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base);
static uint64_t g_geo_pack_small, g_geo_pack_large;
static uint64_t g_geo_color_omits;
// Keep CPU primitive maps and unique capture IDs, never vertex results or GPU
// output. Every reuse compares the original index bytes after the existing
// hazard/wait checks, so CPU edits, GPU writes and storage reuse all invalidate
// the result without depending on write-protection or a hash collision.
typedef struct { uint64_t address; int32_t count, type, prim, restart; uint32_t restart_index, pad; } geo_ix_key;
typedef struct geo_ix_ent {
    geo_ix_key key; uint32_t lo, hi;
    size_t nu, words, unique, raw_n, bytes;
    struct geo_ix_ent *prev, *next;
    uint8_t data[];   // original bytes, normalized primitive map, unique IDs
} geo_ix_ent;
static nvn_hmap g_geo_ix = {.klen = sizeof(geo_ix_key)};
static geo_ix_ent *g_geo_ix_first, *g_geo_ix_last;
static size_t g_geo_ix_bytes;
static uint64_t g_geo_ix_hits, g_geo_ix_misses;
enum { GEO_IX_BYTES = 32 << 20, GEO_IX_ENTRIES = 4096 };
static void geo_ix_unlink(geo_ix_ent *e) {
    if(e->prev)e->prev->next=e->next;else g_geo_ix_first=e->next;
    if(e->next)e->next->prev=e->prev;else g_geo_ix_last=e->prev;
}
static void geo_ix_front(geo_ix_ent *e) {
    e->prev=NULL;e->next=g_geo_ix_first;if(e->next)e->next->prev=e;else g_geo_ix_last=e;g_geo_ix_first=e;
}
static void geo_ix_drop(geo_ix_ent *e) {geo_ix_unlink(e);nvn_hm_del(&g_geo_ix,&e->key);g_geo_ix_bytes-=e->bytes;free(e);}
static geo_ix_ent *geo_ix_get(const geo_ix_key *key,const void *raw,size_t raw_n) {
    geo_ix_ent *e=nvn_hm_get(&g_geo_ix,key);
    if(e&&e->raw_n==raw_n&&!memcmp(e->data,raw,raw_n)){geo_ix_unlink(e);geo_ix_front(e);g_geo_ix_hits++;return e;}
    if(e)geo_ix_drop(e);g_geo_ix_misses++;return NULL;
}
static void geo_ix_put(const geo_ix_key *key,const void *raw,size_t raw_n,uint32_t lo,uint32_t hi,size_t nu,const void *map,size_t words,const void *unique,size_t n_unique) {
    size_t bytes=sizeof(geo_ix_ent)+raw_n+(words+n_unique)*4;
    if(bytes>GEO_IX_BYTES)return;
    geo_ix_ent *old=nvn_hm_get(&g_geo_ix,key);if(old)geo_ix_drop(old);
    while(g_geo_ix_last&&(g_geo_ix_bytes+bytes>GEO_IX_BYTES||g_geo_ix.n>=GEO_IX_ENTRIES))geo_ix_drop(g_geo_ix_last);
    geo_ix_ent *e=malloc(bytes);if(!e)return;
    *e=(geo_ix_ent){.key=*key,.lo=lo,.hi=hi,.nu=nu,.words=words,.unique=n_unique,.raw_n=raw_n,.bytes=bytes};
    memcpy(e->data,raw,raw_n);memcpy(e->data+raw_n,map,words*4);memcpy(e->data+raw_n+words*4,unique,n_unique*4);
    nvn_hm_put(&g_geo_ix,key,e);geo_ix_front(e);g_geo_ix_bytes+=bytes;
}
static int geo_color_omit_(void);
static int geo_color_omit(void) {
    if (!R.has_rt || !R.rt.depth || R.clear_d || R.clear_s) return 0;
    // The answer of the last call with the same targets (each tex_t with its serial, so another texture at the same address does not match), views, clears and color
    // mask: resolving every attachment's Metal texture a draw was about 15 % of a mesh draw's time in Donkey Kong Bananza
    // A byte key: the target record's bytes as they lie (padding included: unequal padding of an equal record only costs a recompute), then the serials, mask and clears
    enum { KEY_RT = sizeof(p_set_rt), KEY_N = KEY_RT + 10 * 8 + 8 };
    uint8_t key[KEY_N]; uint64_t w[10];
    for (int i = 0; i < 8; i++) w[i] = R.rt.color[i] ? R.rt.color[i]->serial : 0;
    w[8] = R.rt.depth->serial; w[9] = (uint64_t)S.chmask.mask;
    memcpy(key, &R.rt, KEY_RT); memcpy(key + KEY_RT, w, sizeof w); memcpy(key + KEY_RT + sizeof w, R.clear_c, 8);
    static uint8_t last[KEY_N]; static int last_r = -1;
    if (last_r >= 0 && !memcmp(key, last, KEY_N)) return last_r;
    memcpy(last, key, KEY_N); last_r = geo_color_omit_(); return last_r;
}
static int geo_color_omit_(void) {
    // Removing an inactive color must not change raster bounds, sample count or
    // layer selection. Keep the general case on the original attachment path.
    id<MTLTexture> d = tex_mtl_replay(R.rt.depth);
    if (!d || d.textureType != MTLTextureType2D || !mtl_fmt_depth(d.pixelFormat) || d.pixelFormat == MTLPixelFormatStencil8) return 0;
    NSUInteger dl = R.rt.has_dview && R.rt.dview.set_levels ? R.rt.dview.base_level : 0;
    NSUInteger w = mip_extent(d.width, dl), h = mip_extent(d.height, dl);
    int n = 0;
    for (int i = 0; i < R.rt.n && i < 8; i++) if (R.rt.color[i]) {
        if (R.clear_c[i] || ((S.chmask.mask >> (4 * i)) & 15)) return 0;
        id<MTLTexture> c = tex_mtl_replay(R.rt.color[i]);
        NSUInteger l = R.rt.has_cview[i] && R.rt.cview[i].set_levels ? R.rt.cview[i].base_level : 0;
        if (!c || c.textureType != MTLTextureType2D || c.sampleCount != d.sampleCount || mip_extent(c.width, l) != w || mip_extent(c.height, l) != h) return 0;
        n++;
    }
    return n != 0;
}
// A run of geometry draws separated only by state changes: all vertex captures
// in one render pass, all GS and compaction dispatches in one compute pass,
// then the raster draws in the open render pass as replay reaches each one.
typedef struct { uint64_t lo, hi; int write; } geo_range;
typedef struct { geo_range r[64]; uint64_t writes; int n, unknown; } geo_access;
static void geo_access_add(geo_access *a, uint64_t lo, uint64_t size, int write) {
    if (!lo) return;
    if (!size || lo > UINT64_MAX-size || nvn_sparse_alias(lo, lo + size)) { a->unknown=1; return; }
    for (int i=0;i<a->n;i++) if (a->r[i].lo==lo && a->r[i].hi==lo+size) {
        a->r[i].write|=write; if(write)a->writes|=1ull<<i; return;
    }
    if (a->n==64) { a->unknown=1; return; }
    a->r[a->n]=(geo_range){lo,lo+size,write};
    if(write)a->writes|=1ull<<a->n; a->n++;
}
// A run moves every capture/GS ahead of every raster draw. Keep that ordering
// only when external buffer accesses cannot communicate between its jobs.
static geo_access geo_access_of(NvProg *pr, NvShader *gs) {
    geo_access a={0};
    for (int i=0;i<16;i++) if (S.vbuf[i].size) geo_access_add(&a,S.vbuf[i].address,S.vbuf[i].size,0);   // an empty stream reads no guest memory (an unknown range otherwise)
    for (int st=0;st<3;st++) {
        NvShader *sh=st==2?gs:pr->sh[st]; if (!sh) continue;
        if (sh->rf.drv_read[0]) a.unknown=1;
        for (int i=0;i<sh->rf.nb;i++) {
            const nvn_rbind *b=&sh->rf.b[i];
            if ((b->kind==NVN_RB_TEX || b->kind==NVN_RB_TEXU || b->kind==NVN_RB_TEXD || b->kind==NVN_RB_TEXA) && b->dtt==MTLTextureTypeTextureBuffer) a.unknown=1;
            if (b->kind==NVN_RB_CBUF || b->kind==NVN_RB_UBOP || b->kind==NVN_RB_SBUFP || b->kind==NVN_RB_TEXU || b->kind==NVN_RB_SAMPU) {
                if (b->reg>=16) { a.unknown=1; continue; }
                const p_bind_buf *u=b->kind==NVN_RB_SBUFP?&S.ssbo[st][b->reg]:&S.ubo[st][b->reg];
                int write=b->kind==NVN_RB_SBUFP && b->rw && !(sh->sb_ro>>b->reg&1);
                geo_access_add(&a,u->addr,b->kind==NVN_RB_CBUF?cb_len(sh,b->reg,u->size):u->size,write);
            } else if (b->kind==NVN_RB_SBUFU || b->kind==NVN_RB_SBUFQ || b->kind==NVN_RB_IMG || b->kind==NVN_RB_IMGU || b->kind==NVN_RB_IMGP || b->kind==NVN_RB_TBUF || b->kind==NVN_RB_TBUFU) a.unknown=1;
        }
    }
    return a;
}
static void *geo_reader_get_p(__unsafe_unretained NvShader *base) {
    if (__builtin_expect(!(base->geo_bg_tried & 0x80), 0)) {
        base->geo_bg_tried |= 0x80;
        base->geo_bgv_v = shader_get_z([NSString stringWithFormat:@"%.16s_bgv", base->key], 0, base->depth_zero);
    }
    return (__bridge void *)base->geo_bgv_v;
}
static inline NvShader *geo_reader_get(__unsafe_unretained NvShader *base) { return (__bridge NvShader *)geo_reader_get_p(base); }
// A passthrough geometry shader cannot change the vertices it passes on: with input of points, lines or triangles, its lean
// kernel (dmsh_geometry.lean) reads only the capture words it decides with, writes the viewport masks and its storage, and the
// program's own vertex and fragment stages draw the kept primitives. Instanced or multi-invocation draws, vertex shaders with
// storage writes (they would run twice) and transform feedback keep the full kernel and its reader. So does a passthrough shader that writes the layer (its reader has it, the
// vertex shader does not): Mario Tennis Fever's atmosphere table (d9c3a99828b4f39f, one 8x8 plane of a 64-plane 3D texture per draw) and its shadow map went to layer 0, and the
// other planes stayed zero: a blue wash over the whole scene. A VS viewport mask also requires the full path: only the final
// VTG stage controls the mask, so rerunning the VS raster entry would incorrectly clip a primitive the GS kept. DM_NVN_GEO_LEAN=0 turns it off.
static void *geo_lean_pick_p(__unsafe_unretained NvProg *pr, __unsafe_unretained NvShader *gs, int topology, int instances) {
    static int lean_on = -1; if (__builtin_expect(lean_on < 0, 0)) { const char *e = getenv("DM_NVN_GEO_LEAN"); lean_on = !(e && !strcmp(e, "0")); }
    __unsafe_unretained NvShader *vs = pr->sh[0]; __unsafe_unretained NvShader *base = pr->sh[2];   // the program holds them, and a geometry shader its kernels
    // A depth-only mesh pipeline uses the host's empty fragment. The
    // lean compute path still replays the original vertex/fragment pair.
    if (!lean_on || instances > 1 || (gs && (gs->geo_invocations != 1 || !pr->sh[1])) || base->geo_invocations != 1 ||
        !vs || vs->discard_fn || vs->viewport_mask || S.tf_on || !(topology == 0 || topology == 1 || topology == 3)) return NULL;
    __unsafe_unretained NvShader *reader = (__bridge NvShader *)geo_reader_get_p(base);
    if (reader && reader->layer_out) return NULL;
    if (__builtin_expect(!(base->geo_lean_tried >> topology & 1), 0)) {
        base->geo_lean_tried |= 1 << topology;
        base->geo_lean_v[topology] = shader_get_z([NSString stringWithFormat:@"%.16s_bl%d", base->key, topology], 2, 0);
    }
    __unsafe_unretained NvShader *lean = base->geo_lean_v[topology];
    if (!lean || !lean->geo_slot || lean->geo_vertices != (uint32_t)nvn_geo_width(topology) || lean->geo_invocations != 1) return NULL;
    if (__builtin_expect(!lean->geo_pso && !lean->geo_pso_failed, 0)) { NSError *e = nil; lean->geo_pso = dev_cps(fn_dev(lean->fn), &e);
        if (!lean->geo_pso || lean->geo_pso.maxTotalThreadsPerThreadgroup < 32) { lean->geo_pso = nil; lean->geo_pso_failed = 1; MLOG("[RED] lean geometry compute %s: %s; the full kernel draws", lean->key, e ? e.localizedDescription.UTF8String : "no 32-thread group"); } }
    if (!lean->geo_pso) return NULL;
    if (__builtin_expect(!g_geo_lean_k[2], 0)) {
        static int failed;
        if (failed) return NULL;
        NSError *error = nil;
        id<MTLLibrary> lib = host_lib("geo_pack", &error);
        const char *names[] = {"geo_lean_cull", "geo_lean_index", "geo_lean_tri"};
        for (int i = 0; i < 3 && lib; i++) {
            id<MTLFunction> fn = [lib newFunctionWithName:@(names[i])];
            g_geo_lean_k[i] = fn ? dev_cps(fn, &error) : nil;
        }
        if (!g_geo_lean_k[0] || !g_geo_lean_k[1] || !g_geo_lean_k[2]) {
            failed = 1; g_geo_lean_k[0] = g_geo_lean_k[1] = g_geo_lean_k[2] = nil;
            MLOG("[RED] lean geometry index kernels: %s", error.localizedDescription.UTF8String); return NULL;
        }
    }
    return (__bridge void *)lean;
}
static inline NvShader *geo_lean_pick(__unsafe_unretained NvProg *pr, __unsafe_unretained NvShader *gs, int topology, int instances) {
    return (__bridge NvShader *)geo_lean_pick_p(pr, gs, topology, instances);
}
// Passthrough geometry as mesh draws: a lean triangle-list draw whose pair has a mesh library, <vertex key>_<kernel key>_m3 (dm/gfx/tools/dmsh_mesh.py, built for the
// pairs in the profile's geo_mesh.tsv), is one mesh draw inside the render pass. A threadgroup per 32 triangles runs the pulling vertex shader per index and the kernel body
// per triangle, and culls what the kernel culls: no capture, no compute, no index compaction, no pass break. Its pipeline is built in the background; until it is ready, and
// for every other pair, the compute path draws. DM_NVN_GEO_MESH=0 turns it off
static int geo_mesh_on(void) {
    static int on = -1;
    if (on < 0) { const char *e = getenv("DM_NVN_GEO_MESH"); on = !(e && !strcmp(e, "0")); if (!on) MLOG("DM_NVN_GEO_MESH=0: passthrough geometry draws through the compute path"); }
    return on;
}
enum { GEO_MESH_PRIMS = 32, GEO_MESH_DRAW_SLOT = 12, GEO_MESH_GS_SLOT = 13 };   // = dmsh_mesh.py PRIMS, DRAW_SLOT, GS_SLOT
typedef struct { uint64_t ib; uint32_t itype, first, count; int32_t base_vertex; uint32_t base_instance, pad; } geo_mesh_args;   // dmsh_mesh.py dm_mesh_draw
static struct { int on, miss; uint32_t prims; __unsafe_unretained id<MTLFunction> fn; __unsafe_unretained NvShader *lean; __unsafe_unretained id<MTLRenderPipelineState> ps; geo_mesh_args a; } g_geo_mesh;
// Triangles a threadgroup of this mesh entry takes: GEO_MESH_PRIMS, or the count its name gives (dm_mesh_p16: dmsh_mesh.py prims_for, when the vertices of 32 exceed the mesh output limit)
static inline uint32_t geo_mesh_prims(__unsafe_unretained id<MTLFunction> f) {
    static __unsafe_unretained id<MTLFunction> last; static uint32_t prims;
    if (__builtin_expect(f != last, 0)) {
        __unsafe_unretained NSString *nm = f.name;
        NSRange r = [nm rangeOfString:@"_p" options:NSBackwardsSearch];
        prims = r.location != NSNotFound ? (uint32_t)[nm substringFromIndex:NSMaxRange(r)].intValue : 0;
        if (!prims || prims > GEO_MESH_PRIMS) prims = GEO_MESH_PRIMS;
        last = f;
    }
    return prims;
}
static struct { NvProg *pr; NvShader *vs, *base, *lean; id<MTLFunction> f; } g_geo_mesh_last;
// Why a geometry draw took the compute path (geo_mesh_fn, geo_mesh_draw, geo_draw_), counted per pair for the log's "geometry compute path" line (mtl_geocomp_stats)
enum { GCP_OFF, GCP_PRIM, GCP_INST, GCP_IND, GCP_INDEX, GCP_RAST, GCP_VS, GCP_STAGES, GCP_LEAN, GCP_NOLIB, GCP_IB, GCP_PSO, GCP_SPLIT, GCP_N };
static const char *const g_gcp_name[GCP_N] = {"mesh draws off", "not a triangle list", "instanced", "indirect", "restart or index type", "rasterizer discard or transform feedback",
    "vertex shader without a pulling entry", "tessellation or mesh stages", "no lean kernel", "no mesh library (recorded as a G row)", "index buffer outside a Metal buffer", "mesh pipeline being built", "depth split"};
static int g_geo_why;   // the reason of the last geo_mesh_fn / geo_mesh_draw that gave the compute path
static uint64_t g_gcp[GCP_N];
enum { GCP_PAIRS = 64 };
// this window's pairs (mtl_geocomp_stats empties it). The encoding thread counts and the frame summary reads, so both hold g_gcp_lk; the shaders stay in g_shcache, so the pointers stay valid
static struct { __unsafe_unretained NvShader *vs; __unsafe_unretained NvShader *gs; uint64_t n; int why; } g_gcp_pair[GCP_PAIRS]; static int g_gcp_npair; static os_unfair_lock g_gcp_lk = OS_UNFAIR_LOCK_INIT;
static void gcp_count(NvProg *pr, int why) {
    NvShader *vs = pr ? pr->sh[0] : nil, *gs = pr ? pr->sh[2] : nil;
    os_unfair_lock_lock(&g_gcp_lk); g_gcp[why]++;
    int i = 0; while (i < g_gcp_npair && !(g_gcp_pair[i].vs == vs && g_gcp_pair[i].gs == gs && g_gcp_pair[i].why == why)) i++;
    if (i < g_gcp_npair) g_gcp_pair[i].n++;
    else if (i < GCP_PAIRS) { g_gcp_pair[i].vs = vs; g_gcp_pair[i].gs = gs; g_gcp_pair[i].why = why; g_gcp_pair[i].n = 1; g_gcp_npair++; }
    os_unfair_lock_unlock(&g_gcp_lk);
}
static NSMutableDictionary *g_geo_mesh_runfn;   // a mesh entry → its run twin (dm_mesh_run..., dmsh_mesh.py), or NSNull: none in the library, or its pipeline failed
static uint64_t g_geo_mesh_runfn_gen;   // changes with every write to g_geo_mesh_runfn (geo_mesh_take caches the last lookup)
// Generated mesh entries inherit the vertex library's constants. Keep their descriptors so fn_dev and fn_dev_b can materialize the defaults or the specialization without the border corrections, as for shader_load.
static id<MTLFunction> geo_mesh_entry(id<MTLLibrary> lib, NSString *name) { return fn_load(lib, name, NULL); }
// The mesh entry takes a triangle list. A restart-enabled draw can use it
// once this draw's CPU-readable indices prove there is no restart marker.
// Do not wait for this proof, or read ahead of writes from other draws.
static int geo_mesh_restart_free(const p_draw_idx *di, uint32_t restart) {
    unsigned isz = 1u << di->itype;
    uint64_t bytes = (uint64_t)di->count * isz, addr = di->ibuf;
    void *buffer; uint64_t offset;
    if ((addr & (isz - 1)) || geo_index_wait(addr, bytes) || index_reports_pending(addr, bytes) ||
        !nvn_host_readable(addr, bytes) || !mtl_addr(addr, bytes, &buffer, &offset)) return 0;
    const uint8_t *src = [(__bridge id<MTLBuffer>)buffer contents];
    return src && !ix_has_index(src + offset, (int)isz, di->count, restart & (isz == 1 ? UINT8_MAX : isz == 2 ? UINT16_MAX : UINT32_MAX));
}
// The mesh entry for this draw's program, or NULL (the compute path draws it)
static void *geo_mesh_fn_p(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    if (__builtin_expect(!geo_mesh_on(), 0)) { g_geo_why = GCP_OFF; return NULL; }
    int prim = dw ? dw->prim : di->prim, instances = dw ? dw->instances : di->instances, count = dw ? dw->count : di->count;
    __unsafe_unretained NvShader *vs = pr->sh[0];
    // Fast repeat hit for consecutive draws of the same program (e.g. DKB's 2k-8k depth-prepass mesh draws/frame):
    // skips geo_lean_pick_p / geo_reader_get_p when pr and its VS/GS match the last resolved mesh entry.
    if (__builtin_expect(pr == g_geo_mesh_last.pr && vs == g_geo_mesh_last.vs && pr->sh[2] == g_geo_mesh_last.base
        && g_geo_mesh_last.f != nil && prim == 4 && count >= 3 && instances == 1 && !(dw ? dw->ind : di->ind)
        && (!di || (di->itype >= 0 && di->itype <= 2 && !S.restart.on))
        && !S.rast_discard && !S.tf_on && (pr->sh[1] || (R.has_rt && R.rt.depth)), 1)) {
        return (__bridge void *)g_geo_mesh_last.f;
    }
    int why = prim != 4 || count < 3 ? GCP_PRIM : instances > 1 ? GCP_INST : (dw ? dw->ind : di->ind) ? GCP_IND : di && (di->itype < 0 || di->itype > 2) ? GCP_INDEX :
              S.rast_discard || S.tf_on || (!pr->sh[1] && (!R.has_rt || !R.rt.depth)) ? GCP_RAST :
              !vs || !vs->has_pull || vs->layer_out || vs->discard_fn || !vs->fn ? GCP_VS : pr->sh[3] || pr->sh[4] ? GCP_STAGES : -1;
    if (why >= 0) { g_geo_why = why; return NULL; }
    __unsafe_unretained NvShader *lean = (__bridge NvShader *)geo_lean_pick_p(pr, nil, 3, instances); if (!lean) { g_geo_why = GCP_LEAN; return NULL; }
    if (di && S.restart.on && !geo_mesh_restart_free(di, S.restart.index)) { g_geo_why = GCP_INDEX; return NULL; }
    // the last pair's answer, without a key string and a dictionary lookup a draw (strong references: a pair cannot be freed and another take its addresses)
    if (vs == g_geo_mesh_last.vs && lean == g_geo_mesh_last.lean) {
        if (!g_geo_mesh_last.f) { g_geo_why = GCP_NOLIB; return NULL; }
        if (pr != g_geo_mesh_last.pr) { g_geo_mesh_last.pr = pr; g_geo_mesh_last.base = pr->sh[2]; }
        return (__bridge void *)g_geo_mesh_last.f;
    }
    if (!vs->geo_mesh) vs->geo_mesh = [NSMutableDictionary dictionary];
    NSString *k = @(lean->key); id f = vs->geo_mesh[k];
    if (!f) {
        NSString *path = [NSString stringWithFormat:@"%@/%.16s_%.16s_m3.metallib", msl_dir_at(vs->msl_lib), vs->key, lean->key];
        id<MTLLibrary> lib = lib_from_file(path, NULL);
        if (!lib && lean->msl_lib != vs->msl_lib) {
            path = [NSString stringWithFormat:@"%@/%.16s_%.16s_m3.metallib", msl_dir_at(lean->msl_lib), vs->key, lean->key];
            lib = lib_from_file(path, NULL);
        }
        NSString *want = [vs->fn.name isEqualToString:@"main0_z"] ? @"dm_mesh_z" : @"dm_mesh";
        f = lib ? geo_mesh_entry(lib, want) : nil;
        if (lib && !f) for (NSString *nm in lib.functionNames) if ([nm hasPrefix:[want stringByAppendingString:@"_p"]]) { f = geo_mesh_entry(lib, nm); break; }   // fewer triangles a group (dm_mesh_p16)
        if (f) { if (!g_geo_mesh_runfn) g_geo_mesh_runfn = [NSMutableDictionary dictionary];   // its run twin: dm_mesh_z_p16 → dm_mesh_run_z_p16
            g_geo_mesh_runfn_gen++; g_geo_mesh_runfn[[NSValue valueWithPointer:(__bridge const void *)f]] = geo_mesh_entry(lib, [@"dm_mesh_run" stringByAppendingString:[((id<MTLFunction>)f).name substringFromIndex:7]]) ?: NSNull.null; }
        static int n; if (f || n++ < 16) MLOG("geometry mesh: vertex %s kernel %s %s", vs->key, lean->key, f ? "has a mesh library" : "has no mesh library: the compute path draws it, and the pipeline record lists the pair (G row)");
        // A lean pair the game draws: the pipeline record's G row asks dmsh_build.py for its mesh library (mesh_pairs), so the libraries follow the pairs a game really draws, recorded as its
        // pipelines are, with no list per game. Once per pair a process (this branch), and the user list keeps each line once
        if (!lib) { pso_record("G\t%.16s\t%.16s\n", vs->key, lean->key); pso_user_record("G\t%.16s\t%.16s\n", vs->key, lean->key); }
        vs->geo_mesh[k] = f = f ?: NSNull.null;
    }
    g_geo_mesh_last.pr = pr; g_geo_mesh_last.vs = vs; g_geo_mesh_last.base = pr->sh[2]; g_geo_mesh_last.lean = lean; g_geo_mesh_last.f = f == NSNull.null ? nil : f;
    if (!g_geo_mesh_last.f) g_geo_why = GCP_NOLIB;
    return (__bridge void *)g_geo_mesh_last.f;
}
static inline id<MTLFunction> geo_mesh_fn(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    return (__bridge id<MTLFunction>)geo_mesh_fn_p(pr, dw, di);
}
static nvn_hmap g_pso_mesh = {.klen = sizeof(pso_key)}; static os_unfair_lock g_pso_mesh_lock = OS_UNFAIR_LOCK_INIT;
static id<MTLFunction> mtk_nop_fragment(void);
static NSObject *g_pso_mesh_building;
static uint8_t g_draw_pso_flags;
static uint64_t g_draw_pso_flags_seq;
// The draw's mesh pipeline for mesh function fn (the draw's own, or its run twin), or NULL while it is built in the background (or when it failed)
static void *geo_mesh_pso_for_p(__unsafe_unretained NvProg *pr, __unsafe_unretained id<MTLFunction> fn, int run) {
    __unsafe_unretained NvShader *vs = pr->sh[0]; __unsafe_unretained NvShader *fs = pr->sh[1];
    static struct { void *vs, *fs, *fn, *ps; uint64_t mpso_sgen; uint32_t rt_fmt_id; uint8_t flags; } fast[2];
    int can_fast = g_draw_pso_flags_seq == g_draw_seq && pc_tp() == g_pc_rep_tp && g_pass.rt_fmt_id != 0 && !g_pso_lmap;
    __typeof__(fast[0]) *fc = &fast[run != 0];
    if (__builtin_expect(can_fast && fc->ps && fc->vs == (__bridge void *)vs && fc->fs == (__bridge void *)fs
        && fc->fn == (__bridge void *)fn && fc->rt_fmt_id == g_pass.rt_fmt_id && fc->mpso_sgen == g_mpso_sgen
        && fc->flags == g_draw_pso_flags, 1)) {
        return fc->ps;
    }
    pso_key k; pso_key_fill(&k, vs, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, 0);
    memset(k.attr, 0, sizeof k.attr); memset(k.attr_hi, 0, sizeof k.attr_hi); memset(k.stream, 0, sizeof k.stream);   // the pipeline pulls its streams: no vertex layout in it
    k.fsfn = (__bridge void *)fn;
    // The last built pipeline's key: depth-prepass mesh draws (Donkey Kong Bananza's map: 1,900-8,000 a frame) ask for the same pipeline draw after draw without the lock and hash lookup
    static pso_key last_k[2]; static void *last_ps[2];
    int slot = run != 0;
    if (last_ps[slot] && !memcmp(&k, &last_k[slot], sizeof k)) {   // NOLINT(bugprone-suspicious-memory-comparison): pso_key_fill zeroes the whole key first, padding included (as the table's own lookup compares it)
        if (can_fast) *fc = (__typeof__(*fc)){(__bridge void *)vs, (__bridge void *)fs, (__bridge void *)fn, last_ps[slot], g_mpso_sgen, g_pass.rt_fmt_id, g_draw_pso_flags};
        return last_ps[slot];
    }
    os_unfair_lock_lock(&g_pso_mesh_lock); id ps = hm_get_id(&g_pso_mesh, &k);
    if (!ps) { if (!g_pso_mesh_building) g_pso_mesh_building = [NSObject new]; hm_put_id(&g_pso_mesh, &k, g_pso_mesh_building); }
    os_unfair_lock_unlock(&g_pso_mesh_lock);
    if (!ps) {
        MTLRenderPipelineDescriptor *d = pso_desc(&k, vs, fs, nil, 0);
        if (pso_desc_has_src1_mrt(d)) {
            MLOG("[RED] geometry mesh pipeline: vertex %s fragment %s: dual-source blending with multiple render targets is unsupported on mesh pipelines", vs->key, fs ? fs->key : "-");
            os_unfair_lock_lock(&g_pso_mesh_lock); hm_put_id(&g_pso_mesh, &k, NSNull.null); os_unfair_lock_unlock(&g_pso_mesh_lock);
            return NULL;
        }
        MTLMeshRenderPipelineDescriptor *m = [MTLMeshRenderPipelineDescriptor new];
        uint64_t off = pso_off(&k, fs, 0);
        m.meshFunction = fn_dev_b(fn, off & FN_OFF_MASK); m.fragmentFunction = fn_dev_b(d.fragmentFunction ?: mtk_nop_fragment(), off);
        m.rasterSampleCount = d.rasterSampleCount; m.alphaToCoverageEnabled = d.alphaToCoverageEnabled;
        for (int i = 0; i < 8; i++) m.colorAttachments[i] = d.colorAttachments[i];
        m.depthAttachmentPixelFormat = d.depthAttachmentPixelFormat; m.stencilAttachmentPixelFormat = d.stencilAttachmentPixelFormat;
        const char *vk = vs->key, *fk = fs ? fs->key : "-", *gk = g_geo_mesh.lean->key; pso_key kk = k;
        dispatch_async(pp_bg_queue(), ^{ @autoreleasepool {
            NSError *e = nil; uint64_t t0 = bp_now();
            id<MTLRenderPipelineState> p = dev_mps(m, &e);
            MLOG("%sgeometry mesh pipeline: vertex %s fragment %s kernel %s, %.1f ms in the background%s%s", p ? "" : "[RED] ", vk, fk, gk, (bp_now() - t0) / 1e6, p ? "" : ": ", p ? "" : e.localizedDescription.UTF8String);
            os_unfair_lock_lock(&g_pso_mesh_lock); hm_put_id(&g_pso_mesh, &kk, p ?: NSNull.null); os_unfair_lock_unlock(&g_pso_mesh_lock);
        } });
        return NULL;
    }
    // A failed pipeline sends the pair back to the compute path for good: with its mesh function still set, every draw of the pair left the geometry runs (geo_run_walk) and drew
    // alone (a mesh output over Metal's limit took Donkey Kong Bananza's translation from about 10 to 22-31 ms a frame)
    if (ps == NSNull.null && run) { g_geo_mesh_runfn[[NSValue valueWithPointer:(__bridge const void *)g_geo_mesh.fn]] = NSNull.null; g_geo_mesh_runfn_gen++; }   // the draws of the pair stay single
    else if (ps == NSNull.null && g_geo_mesh.lean) { vs->geo_mesh[@(g_geo_mesh.lean->key)] = NSNull.null; g_geo_mesh_last.pr = nil; g_geo_mesh_last.vs = nil; g_geo_mesh_last.base = nil; g_geo_mesh_last.f = nil; }
    if (ps == NSNull.null || ps == g_pso_mesh_building) return NULL;
    void *rp = (__bridge void *)ps;
    last_k[slot] = k; last_ps[slot] = rp;   // g_pso_mesh retains built pipelines for the life of the process (entries are never removed)
    if (can_fast) *fc = (__typeof__(*fc)){(__bridge void *)vs, (__bridge void *)fs, (__bridge void *)fn, rp, g_mpso_sgen, g_pass.rt_fmt_id, g_draw_pso_flags};
    return rp;
}
static inline id<MTLRenderPipelineState> geo_mesh_pso_for(__unsafe_unretained NvProg *pr, __unsafe_unretained id<MTLFunction> fn, int run) {
    return (__bridge id<MTLRenderPipelineState>)geo_mesh_pso_for_p(pr, fn, run);
}
static inline void *geo_mesh_pso_p(__unsafe_unretained NvProg *pr) {
    void *ps = geo_mesh_pso_for_p(pr, g_geo_mesh.fn, 0);
    g_geo_mesh.ps = (__bridge id<MTLRenderPipelineState>)ps;
    return ps;
}
static inline id<MTLRenderPipelineState> geo_mesh_pso(__unsafe_unretained NvProg *pr) { return (__bridge id<MTLRenderPipelineState>)geo_mesh_pso_p(pr); }
// Mesh draws gathered into one dispatch. A mesh draw costs the M1 about 2.7 us however few triangles it has: Donkey Kong Bananza's depth prepass draws 420-550 of them a frame
// (vertex f9c807930abd1234, culling kernel 5d537f7630ec3671), each a culling geometry shader over 15-350 triangles, 1.5-1.7 ms of GPU a frame where one draw of the same
// triangles takes 0.5-0.6. A draw that fits waits instead (geo_mesh_take): its record keeps its arguments and the addresses bound at the vertex table's slots for it (g_vt_addr,
// which the mesh stage shares), and the run is drawn as one dispatch of the run twin (dmsh_mesh.py dm_mesh_run...), whose threadgroups find their draw in the table, before:
// any operation but bindings, a program bind and draws (geo_mesh_keeps, from mtl_exec), a draw that is not a mesh draw of the same pair (draw_, geo_mesh_draw), and the end of
// the pass (rp_end). Bindings only change S and dirty flags, so nothing else reaches the encoder in between. The draws of a run then run in one dispatch, whose threadgroups the
// GPU may rasterize in any order, so a run takes only draws whose result does not depend on their order: no colour writes, no stencil writes, depth written only with a test that
// keeps the nearest (or the farthest), and a fragment shader that writes no memory. The fragment table is not in the record: the run is drawn with the table as it is then, so a
// change to it while a run waits draws the run first (enc_r_args, geo_mesh_ft_change), and every draw of a run had the same fragment bindings. Before, a fragment shader with
// any resource kept its draws single: Donkey Kong Bananza's alpha-tested prepass draws (fragment 7f7781d3621f0ce6, two uniform buffers and a discard) drew 1,700-2,800 mesh
// draws a frame one by one, 14-23 fps in those areas. Occlusion query counting may be on (it stays on for the rest
// of the game after the first samples-passed reset): a report ends the run (geo_mesh_keeps) and a pass keeps one slot, so a query's interval holds whole runs, and whether any of its
// samples passed is the same in any order (the nearest fragment of each pixel passes whatever the order), which is what occlusion tests and conditional rendering ask. Only the exact
// count can differ by fragments another order rejects. Donkey Kong Bananza resets that counter once and draws its depth prepass with counting on: refused, no draw ever joined a run.
// DM_NVN_GEO_MESH_RUN=0 turns it off
typedef struct { uint64_t slot[31]; geo_mesh_args d; uint32_t group_end, n; } geo_mesh_rec;   // = dmsh_mesh.py dm_mesh_rec (RUN_SLOTS)
enum { GEO_MESH_RUN = 1024 };
static struct { int n; uint32_t groups, prims; __unsafe_unretained id<MTL4RenderCommandEncoder> en; __unsafe_unretained id<MTLRenderPipelineState> ps; __unsafe_unretained id<MTLRenderPipelineState> run_ps;
                __unsafe_unretained NvShader *vs; __unsafe_unretained NvShader *fs; __unsafe_unretained NvShader *lean; __unsafe_unretained id<MTLFunction> fn; geo_mesh_rec r[GEO_MESH_RUN]; } g_mrun;
static uint64_t g_mrun_draws, g_mrun_runs, g_mrun_ends[5];   // draws drawn in runs, runs; runs ended by an operation, another draw, the pass end, a full table, a change of the fragment table
static int geo_mesh_run_on(void) {
    static int on = -1;
    if (on < 0) { const char *e = getenv("DM_NVN_GEO_MESH_RUN"); on = !(e && !strcmp(e, "0")); if (!on) MLOG("DM_NVN_GEO_MESH_RUN=0: every mesh draw is a dispatch of its own"); }
    return on;
}
// Draw the waiting run (why: index into g_mrun_ends)
static void geo_mesh_flush_(int why) {
    int n = g_mrun.n; if (!n) return;
    g_mrun.n = 0; g_mrun_ends[why]++;
    __unsafe_unretained id<MTL4RenderCommandEncoder> en = g_mrun.en;
    if (!en || (__bridge void *)en != (__bridge void *)g_enc) { static int once; if (!once++) MLOG("[RED] geometry mesh run: its pass ended before the run was drawn; %d draws lost", n); return; }
    g_mrun.r[0].n = (uint32_t)n;
    size_t bytes = sizeof(geo_mesh_rec) * (size_t)n; __unsafe_unretained id<MTLBuffer> b; arena_at at = arena_take_u(bytes, &b); (void)b;
    memcpy(at.cpu, g_mrun.r, bytes);
    [en setRenderPipelineState:g_mrun.run_ps];
    enc_r_mesh_table(en);
    enc_r_vbuf(en, GEO_MESH_DRAW_SLOT, at.gpu);
    [en drawMeshThreadgroups:MTLSizeMake(g_mrun.groups, 1, 1) threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(3 * g_mrun.prims, 1, 1)];
    [en setRenderPipelineState:g_enc_pso ?: g_mrun.ps];   // as the draws left it (or the draw being encoded set it: a fragment table change, geo_mesh_ft_change)
    g_mrun_draws += (uint64_t)n; g_mrun_runs++;
    static int once; if (!once++) MLOG("geometry mesh run: first run, %d draws of vertex %s kernel %s in one dispatch of %u threadgroups", n, g_mrun.vs->key, g_mrun.lean->key, g_mrun.groups);
}
static void geo_mesh_flush(void) { geo_mesh_flush_(0); }
static void geo_mesh_flush_draw(void) { geo_mesh_flush_(1); }
static void geo_mesh_flush_pass(void) { geo_mesh_flush_(2); }
static void geo_mesh_ft_change(void) { if (g_mrun.n) geo_mesh_flush_(4); }
// The operations a waiting run can wait across (mtl_exec): they change bindings, the program or nothing, and draws decide for themselves
static int geo_mesh_keeps(uint32_t op) {
    switch (op) {
        case OP_BIND_PROGRAM: case OP_BIND_UBO: case OP_BIND_UBO_SMALL: case OP_BIND_SSBO: case OP_BIND_TEX: case OP_BIND_TEX1: case OP_BIND_SAMP:
        case OP_BIND_VBUF: case OP_BIND_VBUF1: case OP_BIND_VSTREAM: case OP_BIND_VATTR: case OP_DRAW: case OP_DRAW_IDX: case OP_BEGIN: case OP_JUMP: case OP_CALL: return 1;
        default: return 0;
    }
}
// Whether the draw's result is the same in any order among the draws of a run (see above); the first refusal of each kind is logged
static int geo_mesh_run_fits(__unsafe_unretained NvProg *pr) {
    static const char *const why[] = {"its fragment shader writes memory", "it writes colour", "it writes stencil", "its depth test does not keep the nearest or the farthest",
                                      "it writes depth with a depth bounds test, which reads the depth the run's other draws write"};
    static uint8_t logged;
    __unsafe_unretained NvShader *fs = pr->sh[1]; int r = -1;
    uint32_t attached = 0; for (int i = 0; i < 8; i++) if (g_pass.cfmt[i]) attached |= 1u << i;
    int fw = 0; if (fs) for (int i = 0; i < fs->rf.nb; i++) fw |= fs->rf.b[i].rw;   // any writable binding (storage, image, image atomics, global stores and their log); its reads are the same for every draw (geo_mesh_ft_change)
    if (fw) r = 0;
    else if (draw_color_writes(pr) & attached) r = 1;
    else if (g_pass.hs && S.ds.st && (S.st_wmask[0] || S.st_wmask[1])) r = 2;
    else if (g_pass.hd && S.ds.dw && !(S.ds.dt && (S.ds.df == 1 || S.ds.df == 2 || S.ds.df == 4 || S.ds.df == 5 || S.ds.df == 7))) r = 3;   // NVN NEVER, LESS, LEQUAL, GREATER, GEQUAL
    else if (g_pass.hd && S.ds.dw && S.dbnd.on) { float b_[2]; if (dbnd_resolve(1, S.dbnd.lo, S.dbnd.hi, b_) == DBND_TEST && dbnd_on() && dbnd_hw()) r = 4; }   // the test reads
    // the depth stored when the fragment runs, which depends on the order the run's draws rasterize in (bounds (0.5, 1) over a cleared 1: a draw at 0.2 passes before one at 0.3, fails after)
    if (r < 0) return 1;
    if (!(logged >> r & 1)) { logged |= 1 << r; MLOG("geometry mesh run: a draw of vertex %s draws alone: %s", pr->sh[0] ? pr->sh[0]->key : "-", why[r]); }
    return 0;
}
// The draw about to be dispatched (geo_mesh_encode, with its arguments bound): 1 when it joined the run instead
static int geo_mesh_take(__unsafe_unretained id<MTL4RenderCommandEncoder> en) {
    if (!geo_mesh_run_on()) return 0;
    __unsafe_unretained NvProg *pr = g_geo_program;   // geo_mesh_draw's raster program, held by the draw's own
    if (g_mrun.n && ((__bridge void *)en != (__bridge void *)g_mrun.en || g_geo_mesh.ps != g_mrun.ps || g_geo_mesh.fn != g_mrun.fn || pr->sh[0] != g_mrun.vs || pr->sh[1] != g_mrun.fs)) {
        static int once; if (!once++) MLOG("[RED] geometry mesh run: a draw reached the encoder changed from the run's (first case pass %llu); the run is drawn first", g_stat_pass);
        geo_mesh_flush_draw();
    }
    if (g_mrun.n == GEO_MESH_RUN) geo_mesh_flush_(3);
    if (!g_mrun.n) {
        // An immediate boundary (often a visibility report) leaves no second draw to batch.
        if (g_exec_next) {
            op_hdr next;
            memcpy(&next, g_exec_next, sizeof next);
            if (!geo_mesh_keeps(next.op) && !(next.op == OP_END && g_ret_n)) return 0;
        }
        // Cache the last mesh function's run twin: boxing an NSValue and looking up g_geo_mesh_runfn on every non-batched mesh draw took ~12% of the submit thread on Donkey Kong Bananza's map
        static __unsafe_unretained id<MTLFunction> last_fn; static __unsafe_unretained id last_f; static uint64_t last_gen;
        if ((__bridge void *)g_geo_mesh.fn != (__bridge void *)last_fn || last_gen != g_geo_mesh_runfn_gen) {
            last_f = g_geo_mesh_runfn[[NSValue valueWithPointer:(__bridge const void *)g_geo_mesh.fn]];
            last_fn = g_geo_mesh.fn;
            last_gen = g_geo_mesh_runfn_gen;
        }
        __unsafe_unretained id f = last_f;
        if (!f || f == NSNull.null || !geo_mesh_run_fits(pr)) return 0;   // no twin (a library from before runs, or a pair whose vertex resources are not all constant references)
        __unsafe_unretained id<MTLRenderPipelineState> rps = (__bridge id<MTLRenderPipelineState>)geo_mesh_pso_for_p(pr, f, 1); if (!rps) return 0;   // built in the background: single draws until it is ready
        g_mrun.en = en; g_mrun.ps = g_geo_mesh.ps; g_mrun.run_ps = rps; g_mrun.fn = g_geo_mesh.fn; g_mrun.vs = pr->sh[0]; g_mrun.fs = pr->sh[1]; g_mrun.lean = g_geo_mesh.lean;
        g_mrun.prims = g_geo_mesh.prims; g_mrun.groups = 0;
    }
    geo_mesh_rec *r = &g_mrun.r[g_mrun.n++];
    for (int i = 0; i < 31; i++) r->slot[i] = g_vt_valid >> i & 1 ? g_vt_addr[i] : 0;
    r->d = g_geo_mesh.a; r->n = 0;
    uint32_t tris = g_geo_mesh.a.count / 3; g_mrun.groups += (tris + g_mrun.prims - 1) / g_mrun.prims; r->group_end = g_mrun.groups;
    return 1;
}
// The geometry stage's block of the last mesh draw (geo_mesh_encode) and the stage's non-UBO/SSBO binding generation when that draw ended (geo_mesh_draw):
// the next mesh draw of the same lean shader with that generation unchanged patches that block (g_args_geo_only) instead of encoding it in full.
static struct { const void *sh, *ab; size_t off; uint64_t gen; } g_gme;
// Bind the geometry stage's arguments before draw_body()'s pass-end check so a texture upgrade in encode_args
// re-encodes the draw in a fresh render pass instead of drawing onto the ended pass / active blit compute encoder.
static __attribute__((hot)) void geo_mesh_bind(__unsafe_unretained id<MTLRenderCommandEncoder> en_) {
    __unsafe_unretained id<MTL4RenderCommandEncoder> en = (id<MTL4RenderCommandEncoder>)en_;
    uint32_t tris = g_geo_mesh.a.count / 3;
    __unsafe_unretained id<MTLBuffer> b; arena_at at = arena_take_u(64, &b); (void)b;
    uint32_t info[8] = {0, 1, 0, 0, tris, 0, 0, 0}; memcpy(at.cpu, info, 32); memcpy(at.cpu + 32, &g_geo_mesh.a, sizeof g_geo_mesh.a);
    enc_r_vbuf(en, GEO_MESH_DRAW_SLOT, at.gpu + 32);
    uint64_t save[5]; memcpy(save, g_geo_bind, sizeof save); memset(g_geo_bind, 0, sizeof g_geo_bind); g_geo_bind[3] = at.gpu;
    args_sync_dirty();
    __unsafe_unretained NvShader *lean = g_geo_mesh.lean;
    if (lean->rf.sblen && !lean->ab_gnp) ab_gix_build(lean);
    int sblen_ok = !lean->rf.sblen || (lean->ab_sblen_ok && lean->ab_sblen_cpu && lean->ab_sblen_epoch == g_arena_epoch);
    int geo_patch = !g_res_check_on && g_gme.sh == (__bridge const void *)lean && g_gme.gen == g_args_ngen[2] && sblen_ok && lean->ab_buf && (__bridge const void *)lean->ab_buf == g_gme.ab && lean->ab_off == g_gme.off;
    if (!geo_patch) args_dirty(2);
    g_args_mesh = GEO_MESH_GS_SLOT; g_args_geo_only = geo_patch; encode_args(en, lean, 2, 0); g_args_geo_only = 0; g_args_mesh = 0; args_dirty(2);
    if ((id)g_enc == (id)en) { g_gme.sh = (__bridge const void *)lean; g_gme.ab = (__bridge const void *)lean->ab_buf; g_gme.off = lean->ab_off; g_gme.gen = 0; }
    memcpy(g_geo_bind, save, sizeof save);
}
// The draw itself (draw_body() calls it with its pipeline, vertex/geometry/fragment arguments and pulling layout bound)
static void geo_mesh_encode(__unsafe_unretained id<MTLRenderCommandEncoder> en_) {
    __unsafe_unretained id<MTL4RenderCommandEncoder> en = (id<MTL4RenderCommandEncoder>)en_;
    uint32_t tris = g_geo_mesh.a.count / 3;
    if (geo_mesh_take(en)) return;   // drawn with its run, which sets the mesh stage's table itself (geo_mesh_flush_)
    enc_r_mesh_table(en);
    uint32_t pg = g_geo_mesh.prims;
    [en drawMeshThreadgroups:MTLSizeMake((tris + pg - 1) / pg, 1, 1) threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(3 * pg, 1, 1)];
}
// ---------- NVN2 task and mesh shaders: nvnCommandBufferDrawMeshTasks ----------
// A program's task and mesh shaders are Metal object and mesh functions (dmsh_meshstage.py), kept in the tessellation stages' places (sh[3], sh[4]). The draw goes through draw() with its
// pixel stage alone, a program of its own as a geometry draw's raster stage is, so it takes the render pass and the pixel stage's state like any draw; mtk_pso gives its pipeline and
// mtk_encode binds the two stages and draws. The mesh stage shares the vertex stage's table, as geo_mesh_encode's does, and a task shader has the object stage's; it reads the
// draw's {count, first} at buffer 29 (DMSH_MESH_DRAW_SLOT). A mesh shader with no task has an object function of its own (mesh_obj, dmsh_meshstage.py main0_o), which reads the same:
// Metal holds a mesh grid to DMSH_MESH_GRID threadgroups, so it launches the draw's workgroups in blocks of that many, one object threadgroup a block. Native mesh draws have no
// equivalent fallback: the demanded pipeline must finish compiling before its first draw, so each one built at a draw is recorded as an M row (pso_user.tsv) and the prewarm builds
// the rows before the game reaches them (docs/reference/shaders.md, Native mesh pipelines compiled at their first draw)
static struct { int on, miss; NvShader *ts, *ms; uint32_t first, count; uint64_t ind, ind_rec; } g_mtk;   // ind: an indirect draw's threadgroups (mdx_mask), ind_rec: its {count, first} record
// A task shader's payload past Metal's object payload (DMSH_MESH_PAYLOAD_MAX) goes through a buffer at DMSH_MESH_SPILL_SLOT of both stages (dmsh_meshstage.py payload_spill):
// the Metal payload carries the slice's word offset only. Word 0 holds the slice count, followed by one 16-byte-aligned slice per task workgroup of the draw
static int mtk_spill(const NvShader *ts) { return ts && ts->mesh_payload > DMSH_MESH_PAYLOAD_MAX; }
static NSUInteger mtk_payload_len(const NvShader *ts) { return !ts ? 16 : mtk_spill(ts) ? 16 : (ts->mesh_payload + 15u) & ~15u; }
static void draw_(const p_draw *dw, const p_draw_idx *di);
static uint64_t g_mtk_n, g_mtk_wait;
static nvn_hmap g_pso_mtk = {.klen = sizeof(pso_key)};   // only the submit thread uses it: prewarm workers build pipelines (mtk_build) and the submit thread claims them (warm_claim)
static nvn_hmap g_pso_mtk_evict = {.klen = sizeof(pso_key)}, g_pso_mtk_warm = {.klen = sizeof(pso_key)};
// A mesh pipeline must have a fragment function, where a vertex one need not (validateWithDevice). A task / mesh program with no pixel shader draws depth only (Ocarina of Time's foliage shadows).
// Noted for Metal 4 (fn4_note) and tagged with lib_tag so depth-only mesh pipelines get a stable archive key (arch_key), enter indexed archives, and do not invalidate warm_keys.bin (#4007)
static id<MTLFunction> mtk_nop_fragment(void) {
    static id<MTLFunction> fn; static dispatch_once_t once;
    dispatch_once(&once, ^{ NSError *e = nil; id<MTLLibrary> l = lib_tag(dev_lib(@"fragment void dm_mesh_nop() {}", &e), @"dm_mesh_nop");
        fn = fn4_note([l newFunctionWithName:@"dm_mesh_nop"], l, @"dm_mesh_nop", nil); if (!fn) MLOG("[RED] the empty fragment function did not compile: %s", e.localizedDescription.UTF8String); });
    return fn;
}
// The Metal 4 descriptor of a native mesh pipeline, whole: never specialized from an unspecialized base. Apple's Metal 4 compiler/driver
// (newRenderPipelineStateBySpecializationWithDescriptor:pipeline: on MTL4MeshRenderPipelineDescriptor) drops mesh pipeline state on the specialized
// AGX pipeline (maxTotalThreadgroupsPerMeshGrid = 0 and imageblockSampleLength = 0 on Mac16,7 M4 Pro / macOS 27.2.1 / Metal 32023.922, even when set
// explicitly), non-deterministically zeroes per-primitive outputs and [[primitive_id]] (M5 Pro / M6), and causes guilty_dm=1 MMU interrupts and
// firmware-detected GPU lockups across M3 Pro, M4 Pro, M5 Max and M6 on macOS 26.6 and 27.2.x (Ocarina of Time #3274 / #3275). Whole Metal 4 mesh
// pipelines (both compiled directly and reloaded from the archive via arch_lookup) keep full mesh state and run without hangs. Its depth / stencil
// formats are not named (Metal 4 pipelines serve any). nil when a function has no Metal 4 descriptor (fn4_of: the diagnostic fragment overrides)
static MTL4MeshRenderPipelineDescriptor *mtk_desc4(MTLRenderPipelineDescriptor *d, NvShader *ts, NvShader *ms, id<MTLFunction> ff, uint64_t off) {
    MTL4FunctionDescriptor *mf = fn4_of_b(ms->fn, off & FN_OFF_MASK), *of = ts ? fn4_of_b(ts->fn, off & FN_OFF_MASK) : fn4_of(ms->mesh_obj), *f4 = fn4_of_b(ff, off);
    if (!mf || !of || !f4) return nil;
    MTL4MeshRenderPipelineDescriptor *m = [MTL4MeshRenderPipelineDescriptor new];
    m.meshFunctionDescriptor = mf; m.fragmentFunctionDescriptor = f4; m.maxTotalThreadsPerMeshThreadgroup = ms->mesh_threads;
    m.objectFunctionDescriptor = of; m.payloadMemoryLength = mtk_payload_len(ts); m.maxTotalThreadsPerObjectThreadgroup = ts ? ts->mesh_threads : 1;   // with no task: a block's first workgroup, one thread a block
    m.rasterSampleCount = d.rasterSampleCount; m.alphaToCoverageState = d.alphaToCoverageEnabled ? MTL4AlphaToCoverageStateEnabled : MTL4AlphaToCoverageStateDisabled;
    for (int i = 0; i < 8; i++) pso_col4(m.colorAttachments[i], d.colorAttachments[i]);
    return m;
}
// A native mesh pipeline for key k (mesh shader ms, optional task shader ts, optional pixel shader fs), on any thread, kept in the pipeline archive as compute pipelines are
// (cps_new). With the Metal 4 compiler it is looked up in the archive files (the app's bundle among them): a hit costs a lookup, where a build took 1.9-5 s on an iPad Pro (M5)
// and up to 40 s on an M1 with Metal's own cache cold (Ocarina of Time). On a miss the MTLDevice builds it, which the system's shader cache serves when it holds it, and the
// Metal 4 compiler compiles it again into the current flush period in the background (arch_harvest), so the next start takes it from the file that period writes; the capture
// compiles it whole, which the draw or the prewarm does not wait for. A pipeline written with other pipelines may sit in a plain file, which a compacting prewarm replaces, so one
// taken from such a file then is captured again. Without the compiler, or for a function with no Metal 4 descriptor, only the MTLDevice build. *archived: taken from the archive
static id<MTLRenderPipelineState> mtk_build(const pso_key *k, NvShader *ts, NvShader *ms, NvShader *fs, NSError **error, int *archived) {
    if (archived) *archived = 0;
    if (!k || !ms || !ms->fn || (!ts && !ms->mesh_obj)) return nil;
    MTLRenderPipelineDescriptor *d = pso_desc(k, nil, fs, nil, 0);
    if (!pso_desc_formats_valid(d, NULL, NULL)) return nil;
    if (pso_desc_has_src1_mrt(d)) {
        if (error) *error = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:3 userInfo:@{NSLocalizedDescriptionKey: @"dual-source blending with multiple render targets is unsupported on mesh pipelines"}];
        return nil;
    }
    id<MTLFunction> ff = d.fragmentFunction ?: mtk_nop_fragment();
    pso4_init();
    uint64_t off = pso_off(k, fs, 0);
    MTL4MeshRenderPipelineDescriptor *m4 = g_comp4 ? mtk_desc4(d, ts, ms, ff, off) : nil;
    if (m4) {
        id<MTLRenderPipelineState> ps = nil; int from_run = 0; MTL4PipelineDescriptor *fb_used = nil;
        ps = arch_lookup_sparse_ex(m4, 0, &from_run, NULL, &fb_used);   // a period of mesh pipelines alone is a p file (no vertex layout)
        if (ps) {
            g_mtk_arch++; if (archived) *archived = 1;
            if (from_run && g_compact_enabled && atomic_load(&g_warm_running)) arch_harvest(fb_used ?: m4, 1);
            return ps;
        }
        if (g_pre_tool) {
            // The prebuild tool keeps nothing and only wants the archive capture: capture directly on the worker thread instead
            // of compiling via MTLDevice (dev_mps, a plain compile) and then compiling a second time serially on arch_harvest_q.
            ps = arch_capture_sparse(m4, error, 0, NULL);
            if (ps) g_mtk_built++;
            return ps;
        }
    }
    MTL4FunctionDescriptor *tfd = (off & FN_OFF_SPARSE) && ts ? fn4_of_b(ts->fn, off & FN_OFF_MASK) : nil;
    MTL4FunctionDescriptor *mfd = (off & FN_OFF_SPARSE) ? fn4_of_b(ms->fn, off & FN_OFF_MASK) : nil;
    MTL4FunctionDescriptor *ffd = (off & FN_OFF_SPARSE) ? fn4_of_b(ff, off) : nil;
    int has_sp = fd_sparse_off_true(tfd) || fd_sparse_off_true(mfd) || fd_sparse_off_true(ffd);
    MTL4MeshRenderPipelineDescriptor *m4_fb = m4 ? (MTL4MeshRenderPipelineDescriptor *)mtl4_desc_sparse_off_false(m4) : nil;
    id<MTLRenderPipelineState> (^build_dev_mesh)(uint64_t, NSError **) = ^id<MTLRenderPipelineState>(uint64_t o, NSError **err) {
        MTLMeshRenderPipelineDescriptor *m = [MTLMeshRenderPipelineDescriptor new];
        m.meshFunction = fn_dev_b(ms->fn, o & FN_OFF_MASK); m.fragmentFunction = fn_dev_b(ff, o); m.maxTotalThreadsPerMeshThreadgroup = ms->mesh_threads;
        m.objectFunction = ts ? fn_dev_b(ts->fn, o & FN_OFF_MASK) : fn_dev(ms->mesh_obj); m.payloadMemoryLength = mtk_payload_len(ts); m.maxTotalThreadsPerObjectThreadgroup = ts ? ts->mesh_threads : 1;
        m.rasterSampleCount = d.rasterSampleCount; m.alphaToCoverageEnabled = d.alphaToCoverageEnabled;
        for (int i = 0; i < 8; i++) m.colorAttachments[i] = d.colorAttachments[i];
        m.depthAttachmentPixelFormat = d.depthAttachmentPixelFormat; m.stencilAttachmentPixelFormat = d.stencilAttachmentPixelFormat;
        return dev_mps(m, err);
    };
    if (has_sp && sparse_stage_known_bad(tfd, mfd, ffd)) {
        id<MTLRenderPipelineState> ps = build_dev_mesh(off & ~(uint64_t)FN_OFF_SPARSE, error);
        if (ps) { if (m4) { g_mtk_built++; arch_harvest(m4_fb ?: m4, 0); } else g_mtk_dev++; }
        return ps;
    }
    NSError *e1 = nil;
    id<MTLRenderPipelineState> ps = build_dev_mesh(off, &e1);
    if (!ps && has_sp && err_compiler_died(e1)) {
        NSError *e2 = nil;
        ps = build_dev_mesh(off & ~(uint64_t)FN_OFF_SPARSE, &e2);
        if (ps) {
            sparse_stage_mark_bad(tfd, mfd, ffd);
            MLOG("task / mesh pipeline compiled with dm_sparse_off=false after compiler crash");
            if (m4) { g_mtk_built++; arch_harvest(m4_fb ?: m4, 0); } else g_mtk_dev++;
            return ps;
        }
        if (error) *error = e2 ?: e1;
        return nil;
    }
    if (error && e1) *error = e1;
    if (ps) { if (m4) { g_mtk_built++; arch_harvest(m4, 0); } else g_mtk_dev++; }
    return ps;
}
static void mtk_bind_key(pso_key *k, NvShader *ts, NvShader *ms, NvShader *fs) {
    k->vs = (__bridge void *)ms; k->fs = (__bridge void *)fs;
    k->fsfn = (__bridge void *)(ts ? ts->fn : ms ? ms->fn : nil);   // the third function, distinct from a specialized fragment
}
static void mtk_claim(pso_key *k, NvShader *ts, NvShader *ms, NvShader *fs, id<MTLRenderPipelineState> ps, int archived) {
    if (!ms || !ms->fn || !ps) return;
    mtk_bind_key(k, ts, ms, fs);
    id current = (__bridge id)pso_gen_peek(&g_pso_mtk, &g_pso_mtk_warm, k);
    if (!current || current == NSNull.null) pso_gen_put(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, k, ps, archived && !g_compact_enabled);
}
static id<MTLRenderPipelineState> mtk_pso(NvProg *raster) {
    if (!raster || !g_mtk.ms || !g_mtk.ms->fn) return nil;
    NvShader *ts = g_mtk.ts, *ms = g_mtk.ms, *fs = raster->sh[1];
    if (fs && fs->rf.pv_mask && !pv_hw()) {
        static int pv_mtk_red;
        if (pv_mtk_red++ < 4) MLOG("[RED] native mesh shader %s paired with LDTRAM pixel shader %s on pre-Apple10 GPU (vertex_value<T> requires Apple10+)", ms->key, fs->key);
    }
    pso_key k; pso_key_fill(&k, ms, fs, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, 0);
    k.border |= border_need(ts, 3);
    if (ts && ts->rf.pool && pool_mark_off()) k.pool_mark_off = 1;
    k.sparse |= sbuf_sparse_need_sh(ts, 3);
    k.sb_checked = sb_checked_need3(ts, ms, fs);
    memset(k.attr, 0, sizeof k.attr); memset(k.attr_hi, 0, sizeof k.attr_hi); memset(k.stream, 0, sizeof k.stream);
    mtk_bind_key(&k, ts, ms, fs);
    id ps = (__bridge id)pso_gen_get(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, &k);
    if (ps) return ps == NSNull.null ? nil : ps;
    NSError *error = nil; uint64_t start = bp_now(); int archived = 0;
    ps = mtk_build(&k, ts, ms, fs, &error, &archived);
    uint64_t elapsed = bp_now() - start;
    g_bp_pso_n++; g_bp_pso_ns += elapsed;
    const char *task = ts ? ts->key : "-";
    if (!ps) {
        MLOG("[RED] task / mesh pipeline failed: task %s mesh %s fragment %s: %s", task, ms->key, fs ? fs->key : "-",
             error ? error.localizedDescription.UTF8String : "invalid depth/stencil formats");
        pso_gen_put(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, &k, NSNull.null, 0); return nil;
    }
    int evictable = archived && !(g_compact_enabled && atomic_load_explicit(&g_warm_running, memory_order_relaxed));
    pso_gen_put(&g_pso_mtk, &g_pso_mtk_evict, &g_pso_mtk_warm, &k, ps, evictable);
    k.fsfn = NULL;   // The third function has its own key column; this is not a specialized fragment.
    pso_skey sk; char hex[sizeof sk * 2 + 1];
    pso_skey_from(&k, ms, fs, 0, NULL, &sk); pso_skey_hex(&sk, hex);
    pso_record("M\t%s\t%s\n", task, hex); pso_user_record("M\t%s\t%s\n", task, hex);
    MLOG("task / mesh pipeline: task %s mesh %s fragment %s, %.1f ms%s required at frame %llu", task, ms->key, fs ? fs->key : "-",
         elapsed / 1e6, archived ? " (from the pipeline archive)" : "", (unsigned long long)atomic_load(&g_cur_frame));
    return ps;
}
// The scratch buffer of the mesh shaders whose stage array is a device slice (reflection mesh_spill, dmsh_meshstage.py to_stage, DMSH_MESH_SCRATCH_* in dmsh_abi.h): one buffer for every draw,
// made on first use, in shared storage so that the host writes the head's words and reads the overflow count. Its slices must outnumber the groups the GPU runs at once: with the stage array out of
// threadgroup memory an Apple GPU core holds 3072 threads, 96 groups of 32, and twice that keeps a claim to about two tickets. The Mac reads its GPU's cores (gpu-core-count); iOS GPUs have at
// most 10 (2048 slices). The flags start 0 as a new buffer's bytes do, and a group zeroes its own slice, so nothing clears the buffer between draws
static unsigned gpu_cores(void) {
    unsigned n = 0;
#if TARGET_OS_OSX
    io_iterator_t it;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching("AGXAccelerator"), &it) != KERN_SUCCESS) return 0;   // takes the matching dictionary
    for (io_object_t s; !n && (s = IOIteratorNext(it)); IOObjectRelease(s)) {
        CFTypeRef v = IORegistryEntryCreateCFProperty(s, CFSTR("gpu-core-count"), kCFAllocatorDefault, 0);
        if (v && CFGetTypeID(v) == CFNumberGetTypeID()) CFNumberGetValue((CFNumberRef)v, kCFNumberIntType, &n);
        if (v) CFRelease(v);
    }
    IOObjectRelease(it);
#endif
    return n;
}
static uint32_t *mesh_scratch(uint64_t *gpu) {
    static uint64_t addr; static uint32_t *head; static __strong id<MTLBuffer> buf; static dispatch_once_t once;
    dispatch_once(&once, ^{
        unsigned cores = gpu_cores(), want = cores ? cores * 96 * 2 : TARGET_OS_OSX ? 8192 : 2048, n = 1024;
        while (n < want && n < DMSH_MESH_SCRATCH_SLICES) n <<= 1;
        buf = [g_dev newBufferWithLength:DMSH_MESH_SCRATCH_HEAD + (size_t)n * DMSH_MESH_SCRATCH_STRIDE options:MTLResourceStorageModeShared];
        if (!buf) MDIE("failed to create the mesh scratch buffer (%u slices)", n);
        head = buf.contents; head[DMSH_MESH_SCRATCH_MASK] = n - 1; head[DMSH_MESH_SCRATCH_DONE] = (uint32_t)atomic_load(&g_done);
        res_add(buf); res_commit(); addr = buf.gpuAddress;
        atomic_store(&g_mesh_scr, head);   // post_complete keeps DONE from now on (one it missed before this is only a later reclaim)
        MLOG("mesh scratch: %u slices of %u bytes for the mesh shaders whose stage memory is a device slice (%u GPU cores%s)", n, DMSH_MESH_SCRATCH_STRIDE, cores, cores ? "" : ", not read");
    });
    *gpu = addr;
    return head;
}
// Before a draw of a spilled mesh shader: the tag its groups claim slices with, the fence of the submission being encoded (or the next one), so that no tag a running group holds is DONE or
// older (the commit comes after this store, and the tag only grows); a tag is never 0, a free flag. The groups that found no free slice drew nothing: a red line, the pool is too small
static void mesh_scratch_bind(id<MTL4RenderCommandEncoder> en) {
    uint64_t gpu; uint32_t *head = mesh_scratch(&gpu);
    uint64_t f = atomic_load(&g_sub_open); if (!f) f = atomic_load(&g_fence) + 1;
    __atomic_store_n(head + DMSH_MESH_SCRATCH_TAG, (uint32_t)f ? (uint32_t)f : 1u, __ATOMIC_RELAXED);
    uint32_t over = __atomic_load_n(head + DMSH_MESH_SCRATCH_OVER, __ATOMIC_RELAXED);
    if (over) RED_ONCE(173, "mesh scratch: %u mesh groups found none of the %u slices free and drew nothing (dmsh_abi.h DMSH_MESH_SCRATCH_*: the GPU ran more groups at once than the pool was sized for)", over, head[DMSH_MESH_SCRATCH_MASK] + 1);
    enc_r_vbuf(en, DMSH_MESH_SCRATCH_SLOT, gpu);   // the mesh function's stage array (the table persists; enc_r_vbuf skips an unchanged address)
}
static void mtk_encode(id<MTLRenderCommandEncoder> en_) {
    id<MTL4RenderCommandEncoder> en = (id<MTL4RenderCommandEncoder>)en_; NvShader *ts = g_mtk.ts, *ms = g_mtk.ms;
    enc_r_mesh_table(en);
    if (ms->rf.mesh_spill) mesh_scratch_bind(en);
    uint64_t draw_gpu = g_mtk.ind_rec;
    if (!g_mtk.ind) { id<MTLBuffer> b; size_t o = arena_alloc(16, &b); uint32_t rec[2] = {g_mtk.count, g_mtk.first}; memcpy((uint8_t *)b.contents + o, rec, 8); draw_gpu = b.gpuAddress + o; }
    [en setArgumentTable:g_ot atStages:MTLRenderStageObject];
    za_check(draw_gpu, "object table slot", DMSH_MESH_DRAW_SLOT);
    if (rec_on()) rec_table_op(RO_T_ADDR, g_ot, draw_gpu, DMSH_MESH_DRAW_SLOT); else [g_ot setAddress:draw_gpu atIndex:DMSH_MESH_DRAW_SLOT];
    if (mtk_spill(ts)) {   // the task's payload slices: word 0 their count, the slices from word 4 (mesh_tasks_draw drained indirect draws, so g_mtk.count is exact)
        uint64_t slice = ((uint64_t)ts->mesh_payload + 15u) & ~15ull;
        uint32_t cap = g_mtk.count;
        id<MTLBuffer> sb; size_t so = arena_alloc(16 + (size_t)MAX(cap, 1u) * (size_t)slice, &sb);
        *(uint32_t *)((uint8_t *)sb.contents + so) = cap;
        uint64_t sg = sb.gpuAddress + so;
        za_check(sg, "object table slot", DMSH_MESH_SPILL_SLOT);
        if (rec_on()) rec_table_op(RO_T_ADDR, g_ot, sg, DMSH_MESH_SPILL_SLOT); else [g_ot setAddress:sg atIndex:DMSH_MESH_SPILL_SLOT];
        enc_r_vbuf(en, DMSH_MESH_SPILL_SLOT, sg);   // tracks g_vt_addr[DMSH_MESH_SPILL_SLOT] so later vertex draws rebind slot 11
        static int said; if (!said++) MLOG("task shader %s: its %u-byte payload goes through a buffer (%u workgroups, %llu-byte slices)", ts->key, ts->mesh_payload, cap, (unsigned long long)slice);
    }
    // A task shader's threadgroups are the draw's workgroups; with no task, the object function's are blocks of DMSH_MESH_GRID of them (mdx_mask writes their count at +16)
    MTLSize to = MTLSizeMake(ts ? ts->mesh_threads : 1, 1, 1), tm = MTLSizeMake(ms->mesh_threads, 1, 1);
    if (g_mtk.ind) za_check(g_mtk.ind, "indirect mesh draw record", -1);
    if (g_mtk.ind) [en drawMeshThreadgroupsWithIndirectBuffer:g_mtk.ind + (ts ? 0 : 16) threadsPerObjectThreadgroup:to threadsPerMeshThreadgroup:tm];
    else [en drawMeshThreadgroups:MTLSizeMake(ts ? g_mtk.count : (g_mtk.count + DMSH_MESH_GRID - 1) / DMSH_MESH_GRID, 1, 1) threadsPerObjectThreadgroup:to threadsPerMeshThreadgroup:tm];
}
// DrawMeshTasksIndirect: {count, first}, which the game's culling writes earlier in the submission, while Metal's indirect mesh draw takes {x, y, z}. mdx_run copies the count to a {count, 1, 1} on the
// GPU (and the object blocks of a mesh shader with no task, mtk_encode), before the render pass and for every such draw up to the next write, and the task or object function reads
// {count, first} from the record itself. Reading the record on the CPU instead took a wait for the GPU at each hazard:
// 73 % of the submit thread in Ocarina of Time's Kokiri Forest, frames of 90 ms and more against 25 ms of GPU work
static void mesh_tasks_draw(const p_draw *dw) {
    if (!S.prog || (!dw->ind && dw->count <= 0)) return;
    // Diagnostic DM_NVN_SKIP_MESH=1 (off by default): drops every task / mesh draw, as DM_NVN_SKIP_FS drops draws by fragment shader, to measure what they cost in all (the picture is wrong)
    { static int skip = -1; if (skip < 0) { const char *e = getenv("DM_NVN_SKIP_MESH"); skip = e && atoi(e); if (skip) MLOG("DM_NVN_SKIP_MESH: task / mesh draws dropped (diagnostic; the picture is wrong)"); } if (skip) return; }
    __unsafe_unretained NvProg *pr = prog_get(S.prog);
    if (skip_fs_draw(pr)) return;   // DM_NVN_SKIP_FS by the fragment shader, as for other draws
    NvShader *ts = pr ? pr->sh[3] : nil, *ms = pr ? pr->sh[4] : nil;
    if (ts && ts->mesh_kind != 1) ts = nil;
    if (!ms || ms->mesh_kind != 2 || !ms->fn || (ts ? !ts->fn : !ms->mesh_notask || !ms->mesh_obj)) {
        RED_ONCE(150, "DrawMeshTasks without its task and mesh shaders (task %s mesh %s): draw skipped", ts ? ts->key : "-", ms ? ms->key : "-"); return; }
    if (ts && mtk_spill(ts) != (ms->mesh_payload > DMSH_MESH_PAYLOAD_MAX)) {
        RED_ONCE(175, "DrawMeshTasks task %s (%u-byte payload) and mesh %s (%u-byte payload) disagree on payload spill: draw skipped", ts->key, ts->mesh_payload, ms->key, ms->mesh_payload); return; }
    ua_prepare_prog(pr, 1u << 3 | 1u << 4);
    image_prepare(pr, 1u << 3 | 1u << 4);
    if (g_nubd && (g_enc || ubd_lazy()) && ((ts && ubd_conflict_sh(ts, 3)) || ubd_conflict_sh(ms, 4))) { g_ubd_conflicts++; rp_end(); ubd_land(); }   // as draw_ does for its stages
    if (g_enc && g_pass_vbar) rp_end();   // an in-pass vertex barrier does not order task/mesh stages
    rt_sub_check(pr);   // check task/mesh/fragment stages before draw_() swaps in the pixel-only stand-in
    NvProg *raster = pr->geo_lean_raster;   // the pixel stage alone
    if (!raster || raster->sh[1] != pr->sh[1] || raster->sh[0]) { raster = [NvProg new]; raster->sh[1] = pr->sh[1]; pr->geo_lean_raster = raster; }
    uint32_t first = (uint32_t)dw->first, count = (uint32_t)dw->count;
    uint32_t dim[3] = {1, 1, 1};
    uint64_t ind = 0, ind_rec = 0;
    int is3d = (dw->prim == DM_PRIM_MESH_TASKS_3D);
    if (!dw->ind) {
        if (is3d) {
            if (dw->instances <= 0 || dw->base_instance <= 0) return;
            dim[0] = (uint32_t)dw->count; dim[1] = (uint32_t)dw->instances; dim[2] = (uint32_t)dw->base_instance;
            count = (uint32_t)((uint64_t)dim[0] * dim[1] * dim[2]); first = 0;
            if (!count) return;
        } else { dim[0] = count; }
    }
    __unsafe_unretained id<MTLBuffer> c0_buf = nil; uint64_t c0_gpu = 0; uint8_t *c0_cpu = NULL;
    if (mtk_spill(ts)) {
        if (dw->ind) {   // size the spill buffer to the exact GPU-written count (as tg_spill does in nvn_mtl.m dispatch) and draw directly from {count, first}
            mdi_wait();
            size_t rlen = is3d ? 12 : 8;
            if (!nvn_host_readable(dw->ind, rlen)) { RED_ONCE(176, "indirect DrawMeshTasks of %s with payload in a device buffer: its record at %#llx is in an unmapped page of a sparse pool; skipped", ts->key, (unsigned long long)dw->ind); return; }
            uint32_t rec[3] = {0, 0, 1}; memcpy(rec, (const void *)(uintptr_t)dw->ind, rlen);
            if (is3d) { dim[0] = rec[0]; dim[1] = rec[1]; dim[2] = rec[2]; count = rec[0] * rec[1] * rec[2]; first = 0; }
            else { count = rec[0]; first = rec[1]; dim[0] = count; }
            static int once; if (!once++) MLOG("task shader %s: indirect draw with %u-byte payload in a device buffer; the replay waits for the GPU to read its %u workgroups", ts->key, ts->mesh_payload, count);
            if (!count) return;
        }
        uint64_t slice = ((uint64_t)ts->mesh_payload + 15u) & ~15ull;
        if ((uint64_t)count > (g_dev.maxBufferLength - (4u << 20)) / slice) {
            RED_ONCE(177, "DrawMeshTasks of %s: %u workgroups of %llu-byte payload exceed Metal's largest buffer; skipped", ts->key, count, (unsigned long long)slice); return; }
    } else if (dw->ind) { void *mb; uint64_t mo;
        uint64_t mkey = is3d ? dw->ind + 1 : dw->ind;
        uint64_t site = is3d && g_exec_cur ? mdx_site(g_exec_cur, g_ret, g_ret_n) : 0;
        uint32_t mwords = is3d ? 3u : 0u;
        if (!mdx_find_ex(dw->ind, mkey, mwords, &ind) || (is3d && !mdx_find_c0(dw->ind, site, &c0_buf, &c0_gpu, &c0_cpu))) {
            uint64_t r = mdx_run(dw, NULL);
            if (!mdx_find_ex(dw->ind, mkey, mwords, &ind) && r) ind = r;
            if (is3d && !mdx_find_c0(dw->ind, site, &c0_buf, &c0_gpu, &c0_cpu)) c0_cpu = NULL;
        }
        if (!ind || (!is3d && !mtl_gpu_addr(dw->ind, 8, &mb, &mo, &ind_rec))) { RED_ONCE(154, "DrawMeshTasksIndirect record at %#llx is in no memory pool: draw skipped", (unsigned long long)dw->ind); return; }
        if (is3d) {
            ind_rec = ind + 32;   // mdx_mask wrote {count, 0} at +32 for DMSH_MESH_DRAW_SLOT (3D source holds {x, y, z}, not {count, first})
            if (!c0_cpu) { mdi_wait(); if (nvn_host_readable(dw->ind, 12)) memcpy(dim, (const void *)(uintptr_t)dw->ind, 12); }
        }
    }
    PD("m %llu mesh tasks task=%s mesh=%s fs=%s first=%d count=%d indirect=%#llx", g_stat_pass + !g_enc, ts ? ts->key : "-", ms->key, pr->sh[1] ? pr->sh[1]->key : "-", (int)first, (int)count, (unsigned long long)dw->ind);   // the draw_ below is a stand-in triangle
    g_mtk.on = 1; g_mtk.miss = 0; g_mtk.ts = ts; g_mtk.ms = ms; g_mtk.first = first; g_mtk.count = count;
    g_mtk.ind = ind; g_mtk.ind_rec = ind_rec;
    memcpy(g_mtk_dim, dim, sizeof dim);
    g_mtk_c0_buf = (__bridge void *)c0_buf; g_mtk_c0_gpu = c0_gpu; g_mtk_c0_cpu = c0_cpu;
    g_geo_program = raster;
    p_draw triangle = {.prim = 4, .count = 3, .instances = 1};
    draw_(&triangle, NULL);
    g_geo_program = nil; g_mtk.on = 0;
    g_mtk_c0_buf = NULL; g_mtk_c0_gpu = 0; g_mtk_c0_cpu = NULL;
    if (g_mtk.miss) { g_mtk_wait++; return; }
    swrite_note(pr);
    if (!g_mtk_n++) MLOG("task / mesh: first draw, task %s mesh %s fragment %s, %u workgroups from %u%s", ts ? ts->key : "-", ms->key, pr->sh[1] ? pr->sh[1]->key : "-", g_mtk.count, g_mtk.first, ind ? " (indirect)" : "");
}
static uint64_t g_geo_mesh_n, g_geo_mesh_wait;   // mesh draws; draws the compute path drew while their mesh pipeline was built
static int geo_mesh_draw(__unsafe_unretained NvProg *pr, const p_draw *dw, const p_draw_idx *di) {
    __unsafe_unretained id<MTLFunction> fn = (__bridge id<MTLFunction>)geo_mesh_fn_p(pr, dw, di); if (!fn) return 0;
    uint64_t ib = 0;
    if (di && !ib_gpu_addr(di->ibuf, di->count ? ((uint64_t)di->count << di->itype) : 1, &ib, NULL)) { g_geo_why = GCP_IB; return 0; }
    // The synthetic raster program below keeps only VS/FS and drops di, so draw_()'s ubd_conflict cannot see the lean GS's
    // stage-2 bindings or an indexed draw's index buffer. Land conflicting inline updates before encoding, as native task/mesh
    // draws do for their stages; shadowable uniform reads keep their deferral.
    __unsafe_unretained NvShader *lean = pr->sh[2]->geo_lean_v[3];
    if (g_nubd && (g_enc || ubd_lazy()) && (ubd_conflict_sh(lean, 2) || (di && di->ibuf && ubd_hits(di->ibuf, di->ibuf + ((uint64_t)di->count << di->itype))))) { g_ubd_conflicts++; rp_end(); ubd_land(); }
    if (g_enc && g_pass_vbar) rp_end();   // an in-pass vertex barrier does not order mesh stages
    rt_sub_check(pr);   // check the real program including geometry stage before draw() swaps in raster
    uint32_t bi = (uint32_t)(dw ? dw->base_instance : di->base_instance);
    __unsafe_unretained NvProg *raster = pr->geo_lean_raster;
    if (__builtin_expect(!raster || raster->sh[0] != pr->sh[0] || raster->sh[1] != pr->sh[1], 0)) {
        NvProg *nr = [NvProg new]; nr->sh[0] = pr->sh[0]; nr->sh[1] = pr->sh[1]; pr->geo_lean_raster = nr; raster = nr;
    }
    if (g_mrun.n && (pr->sh[0] != g_mrun.vs || pr->sh[1] != g_mrun.fs || fn != g_mrun.fn || (__bridge void *)g_enc != (__bridge void *)g_mrun.en)) geo_mesh_flush_draw();
    g_geo_mesh.on = 1; g_geo_mesh.miss = 0; g_geo_mesh.fn = fn; g_geo_mesh.prims = geo_mesh_prims(fn); g_geo_mesh.lean = lean;
    g_geo_mesh.a = (geo_mesh_args){ib, di ? 1u << di->itype : 0, dw ? (uint32_t)dw->first : 0, (uint32_t)(dw ? dw->count : di->count), di ? di->base_vertex : 0, bi, 0};
    g_geo_program = raster;
    p_draw synthetic = {.prim = 4, .count = 3, .instances = 1, .base_instance = (int32_t)bi};
    g_geo_omit_colors = geo_color_omit();
    draw(&synthetic, NULL);
    g_geo_omit_colors = 0;
    // The draw bound the geometry stage's arguments in the vertex table and the vertex stage's for its raster program: those stages encode again. The fragment stage's block is the one
    // the raster program's fragment shader had, from the same bindings, so it stays: re-encoded at every mesh draw, it moved in the frame arena and its address split every run (geo_mesh_ft_change)
    { uint64_t f = g_args_gen[1], fn1 = g_args_ngen[1], fo1 = g_args_ogen[1], ft1 = g_args_tgen[1], fl1 = g_args_last_gen[1], fbt = g_fb_tgen, fbl = g_fb_last_agen; g_geo_program = nil; g_geo_mesh.on = 0; args_dirty_all(); if (!g_geo_mesh.miss) { g_args_gen[1] = f; g_args_ngen[1] = fn1; g_args_ogen[1] = fo1; g_args_tgen[1] = ft1; g_args_last_gen[1] = fl1; g_fb_tgen = fbt; g_fb_last_agen = fbl; g_gme.gen = g_args_ngen[2]; } }   // the fragment bindings' generation, as the draw wrote its block
    if (g_geo_mesh.miss) { g_geo_mesh_wait++; g_geo_why = GCP_PSO; return 0; }
    // the kernel's storage writes, noted as its arguments were encoded (always: geo_mesh_encode), so a drain's list of later writes holds them (g_wr_tracked, drw_valid)
    swrite_note(pr); udc_note_draw(pr, 0); g_wr_epoch++; g_wr_tracked++; g_mdx_epoch++;
    if (!g_geo_mesh_n++) MLOG("geometry mesh: first mesh draw, vertex %s kernel %s, %u triangles", pr->sh[0]->key, g_geo_mesh.lean->key, g_geo_mesh.a.count / 3);
    return 1;
}
typedef struct {
    const uint8_t *op;
    NvProg *pr; NvShader *vs, *gs, *reader;
    id<MTLRenderPipelineState> capture;
    p_draw dw, vertex_range; p_draw_idx di; int has_di;
    uint32_t first_instance, groups, emits;
    uint64_t np; size_t unique_count, nu;
    uint64_t input, output, raw, packed, packed_size, cnt, map, capture_ix, info, capture_info, args, job;
    uint64_t compact_map;   // a compact capture (nvn_geometry.h): the positions the geometry stage reads through, 0 = map
    const uint32_t *runs; size_t nruns;   // and its runs of IDs, {position, length} pairs in the scratch, each with a capture_info of its own
    geo_access access;
    uint64_t lean_job;
    uint32_t capture_words, direct_count;
    int lean;
    uint64_t gs_dispatch, pack_dispatch;   // geo_prep_gpu: the geometry kernel's and the compaction's threadgroup counts, written on the GPU
    int why;   // why it took the compute path (GCP_*), for a draw prepared ahead of its pass
} geo_job;
enum { GEO_RUN = 64 };
static geo_job g_geo_run[GEO_RUN];
// A run's accesses so far, as two sorted sets of disjoint half-open intervals: the union of its jobs' writes and of their
// reads. A job conflicts with some earlier job of the run exactly when one of its ranges meets the writes or one of its writes
// meets the reads (the pairwise rule: read/read pairs cannot communicate), and overlap with a union is overlap with one of its members,
// so merging touching or overlapping intervals loses nothing. Checking each job against every earlier one cost O(n^2) range
// scans a run: about 8 % of the submit thread in Donkey Kong Bananza (58-draw runs, hundreds of geometry draws a frame).
typedef struct { uint64_t lo[GEO_RUN * 64], hi[GEO_RUN * 64]; int n; } geo_span_set;
static int geo_span_first(const geo_span_set *s, uint64_t lo) {   // the first interval that ends after lo (branch-free halving)
    const uint64_t *h = s->hi; int base = 0, n = s->n;
    if (!n) return 0;
    while (n > 1) { int half = n / 2; base = h[base + half - 1] <= lo ? base + half : base; n -= half; }
    return base + (h[base] <= lo);
}
static int geo_span_meets(const geo_span_set *s, uint64_t lo, uint64_t hi) { int i = geo_span_first(s, lo); return i < s->n && s->lo[i] < hi; }
static void geo_span_add(geo_span_set *s, uint64_t lo, uint64_t hi) {
    int i = geo_span_first(s, lo), j = i;
    if (i < s->n && s->lo[i] <= lo && hi <= s->hi[i]) return;   // already covered: most of a run's shared reads
    if (i > 0 && s->hi[i - 1] == lo) i--;   // touching on the left
    while (j < s->n && s->lo[j] <= hi) { lo = MIN(lo, s->lo[j]); hi = MAX(hi, s->hi[j]); j++; }
    if (i < j) { lo = MIN(lo, s->lo[i]); hi = MAX(hi, s->hi[i]); }
    // replace [i, j) by the one merged interval
    int d = 1 - (j - i);
    if (d) { memmove(s->lo + j + d, s->lo + j, (size_t)(s->n - j) * 8); memmove(s->hi + j + d, s->hi + j, (size_t)(s->n - j) * 8); s->n += d; }
    s->lo[i] = lo; s->hi[i] = hi;
}
typedef struct { geo_span_set w, r; int unknown; } geo_run_access;
static int geo_run_conflict(const geo_run_access *u, const geo_access *a) {
    if (u->unknown || a->unknown) return 1;
    for (int k = 0; k < a->n; k++) {
        if (geo_span_meets(&u->w, a->r[k].lo, a->r[k].hi)) return 1;
        if ((a->writes >> k & 1) && geo_span_meets(&u->r, a->r[k].lo, a->r[k].hi)) return 1;
    }
    return 0;
}
static void geo_run_note(geo_run_access *u, const geo_access *a) {
    u->unknown |= a->unknown;
    for (int k = 0; k < a->n; k++) geo_span_add(a->writes >> k & 1 ? &u->w : &u->r, a->r[k].lo, a->r[k].hi);
}
static int g_geo_nrun;
static uint64_t g_geo_dependency_splits;
// 1: j is ready; 0: this draw draws nothing; -1: cannot join an open run.
static int geo_prep(NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, geo_job *j, int may_wait, uint32_t primitive_base) {
    *j = (geo_job){.pr = pr, .vs = pr ? pr->sh[0] : nil, .gs = pr ? pr->sh[2] : nil,
                   .dw = dw0 ? *dw0 : (p_draw){0}, .di = di0 ? *di0 : (p_draw_idx){0}, .has_di = di0 != NULL};
    NvShader *vs = j->vs, *base = j->gs;
    if (!vs || !vs->geo_fn || !base || !base->geo_vertices || pr->sh[3] || pr->sh[4]) {
        if (!may_wait) return -1;
        static int red; if (red++ < 8) MLOG("[RED] geometry draw cannot capture this pipeline (vertex %s, geometry %s, tessellation %d, feedback %d)", vs ? vs->key : "-", base ? base->key : "-", !!(pr->sh[3] || pr->sh[4]), S.tf_on); return 0;
    }
    if (di0 && (j->di.itype < 0 || j->di.itype > 2)) { if (may_wait) MLOG("[RED] geometry index type %d is invalid", j->di.itype); return 0; }
    uint64_t ind = dw0 ? j->dw.ind : j->di.ind;
    // A run may not read indirect records or prepare an unaligned stream ahead
    // of intervening draws. The single-draw path keeps main's ordered copies.
    if (!may_wait) {
        if (ind) return -1;
        // An empty stream has nothing to prepare, a CPU fill at most (vbuf_unaligned): FINAL FANTASY XII THE ZODIAC AGE leaves one bound at address 1, size 0, which kept every one of its geometry draws out of a run
        for (int i = 0; i < 16; i++) if (S.vbuf[i].size && (S.vbuf[i].address & 3)) return -1;
    }
    int drained = g_geo_split_depth != 0;
    if (geo_conversion_hazard(vs)) {
        if (!may_wait) return -1;
        if (!geo_sync_cpu(&drained)) return 0;
    }
    if (ind && geo_indirect_args(dw0 ? &j->dw : NULL, di0 ? &j->di : NULL, &drained, "geometry") <= 0) return 0;
    int prim = dw0 ? j->dw.prim : j->di.prim, topology = nvn_geo_topology(prim);
    int count = dw0 ? j->dw.count : j->di.count, instances = dw0 ? j->dw.instances : j->di.instances;
    uint32_t first_instance = (uint32_t)(dw0 ? j->dw.base_instance : j->di.base_instance);
    g_draw_binst = first_instance;
    if (count <= 0 || instances < 0) return 0;
    if (!instances) instances = 1;
    if (topology < 0 || count > (1 << 22)) { if (may_wait) MLOG("[RED] geometry primitive %d or count %d exceeds the assembly path", prim, count); return 0; }
    if (!drained && di0 && geo_index_wait(j->di.ibuf, (uint64_t)count << j->di.itype)) {
        if (!may_wait) return -1;
        if (!geo_sync_cpu(&drained)) return 0;
    }
    if (cp_on()) { if (drained) g_cp_geo_waited++; else g_cp_geo_safe++; }
    // The kernel for this topology and the reader, looked up by name once per geometry shader: building the names on every draw took about 40 % of geo_prep's time
    // in Donkey Kong Bananza (an NSString format, a substring and two dictionary lookups a draw, at hundreds of geometry draws a frame)
    if (!(base->geo_bg_tried >> topology & 1)) {
        base->geo_bg_tried |= 1 << topology;
        base->geo_bg_v[topology] = shader_get_z([NSString stringWithFormat:@"%.16s_bg%d", base->key, topology], 2, 0);
    }
    NvShader *gs = base->geo_bg_v[topology], *reader = geo_reader_get(base);
    if (!gs || !reader) return 0;
    j->access=geo_access_of(pr,gs);
    NvShader *lean = geo_lean_pick(pr, gs, topology, instances);
    if (lean) gs = lean;
    uint32_t record = lean ? gs->geo_words : GEO_CAPTURE_WORDS;
    id<MTLRenderPipelineState> capture = geo_capture_pso(vs); if (!capture) return 0;
    if (!gs->geo_pso) { NSError *e = nil; gs->geo_pso = dev_cps(fn_dev(gs->fn), &e);   // fn_dev: a kernel that samples has the border corrections' constant (kept)
        if (!gs->geo_pso) { MLOG("[RED] geometry compute %s: %s", gs->key, e.localizedDescription.UTF8String); return 0; } }
    if (gs->geo_pso.maxTotalThreadsPerThreadgroup < 32) { MLOG("[RED] geometry kernel cannot run a 32-thread group"); return 0; }

    uint32_t lo = UINT32_MAX, hi = 0; size_t nu = 0;
    int restart = di0 && S.restart.on;
    int isz = di0 ? 1 << j->di.itype : 0;
    uint32_t restart_index = S.restart.index & (isz == 1 ? UINT8_MAX : isz == 2 ? UINT16_MAX : UINT32_MAX);
    if (di0 && (j->di.itype < 0 || j->di.itype > 2 || !nvn_host_readable(j->di.ibuf, (uint64_t)count * isz))) {
        if (may_wait) MLOG("[RED] geometry index buffer is not readable"); return 0;
    }
    size_t raw_n=(size_t)count*isz;
    geo_ix_key ixkey={.address=j->di.ibuf,.count=count,.type=j->di.itype,.prim=prim,.restart=restart,.restart_index=restart?restart_index:0};
    geo_ix_ent *cached=di0?geo_ix_get(&ixkey,(const void *)(uintptr_t)j->di.ibuf,raw_n):NULL;
    uint32_t *order=NULL;const uint8_t *source=(const uint8_t *)(uintptr_t)j->di.ibuf;
    int keep=di0!=NULL;
    if(cached){lo=cached->lo;hi=cached->hi;nu=cached->nu;}
    else {
      order=malloc((size_t)count*4+(keep?raw_n:0));
      if(!order){MLOG("[RED] geometry index allocation failed");return 0;}
      if(keep){uint8_t *snapshot=(uint8_t *)(order+count);memcpy(snapshot,source,raw_n);source=snapshot;}
      for (int i = 0; i < count; i++) {
        uint32_t v = (uint32_t)i;
        if (di0) { v = 0; memcpy(&v, source + (size_t)i * isz, isz); }
        order[i] = v;
        if (restart && v == restart_index) continue;
        lo = MIN(lo, v); hi = MAX(hi, v); nu++;
      }
    }
    if (!nu) { free(order); return 0; }
    int64_t first = di0 ? (int64_t)lo + j->di.base_vertex : j->dw.first;
    uint64_t span = (uint64_t)hi - lo + 1;
    if (first < 0 || first + span > (uint64_t)UINT32_MAX + 1) { free(order); if (may_wait) MLOG("[RED] geometry vertex range is outside 32-bit vertex IDs"); return 0; }
    // Normalize only after assembly, so a restart value cannot collide with a
    // normalized vertex number. Indexed captures use a sorted unique index list.
    size_t words = cached?cached->words:nvn_geo_assemble(prim, order, count, restart, restart_index, NULL, 0);
    int width = nvn_geo_width(topology);
    uint64_t np = words == SIZE_MAX ? 0 : words / width;
    if (!np) { free(order); return 0; }
    // Vertex IDs far apart: a compact capture when it saves real memory and takes few draws (nvn_geometry.h). nu counts references, so span > nu means holes for certain
    uint32_t *ids = NULL; size_t id_n = 0, id_runs = 0; uint64_t cspan = span;
    if (di0 && record && span > nu && (span - nu) * instances * record * 4 >= GEO_COMPACT_MIN) {
        uint32_t *copy = NULL; ids = malloc(nu * 4);
        if (ids && cached) { id_n = cached->unique; memcpy(ids, cached->data + raw_n + words * 4, id_n * 4); }
        else if (ids && (copy = malloc((size_t)count * 4))) { memcpy(copy, order, (size_t)count * 4); id_n = geo_capture_unique(copy, count, restart, restart_index, lo, span, ids, nu); if (id_n == SIZE_MAX) id_n = 0; }
        free(copy);
        id_runs = nvn_geo_capture_runs(ids, id_n);
        if (id_n && id_runs <= GEO_COMPACT_RUNS) cspan = id_n; else { free(ids); ids = NULL; id_runs = 0; }
    }
    uint64_t groups = np * (uint64_t)instances * gs->geo_invocations;
    if (groups > UINT32_MAX || cspan * (uint64_t)instances > (256ull << 20) / (MAX(record, 1u) * 4) ||
        (uint64_t)first_instance + instances > (uint64_t)UINT32_MAX + 1) {
        free(order); free(ids);
        if (may_wait && !geo_split(pr, dw0 ? &j->dw : NULL, dw0 ? NULL : &j->di, count, instances, first_instance, primitive_base))
            MLOG("[RED] geometry draw exceeds the capture or invocation bound");
        return may_wait ? 0 : -1;
    }
    uint32_t emits = gs->geo_index_stride ? gs->geo_vertices : 0;   // 0: the GS writes storage buffers only
    uint64_t input_size = MAX(cspan * instances * record * 4, 4ull);
    uint64_t output_size = emits ? groups * emits * gs->geo_stride * 4 : 4;
    uint64_t raw_size = emits ? groups * gs->geo_index_stride * 4 : 4;
    uint64_t packed_size = emits ? groups * emits * (gs->geo_output == 7 ? 3 : gs->geo_output == 6 ? 2 : 1) * 4 : 4;
    uint64_t count_size = emits ? (groups + (groups + 63) / 64) * 4 : 4;
    uint64_t total = input_size + output_size + raw_size + packed_size + count_size + words * 4 + nu * 4 + sizeof(nvn_geo_capture) + sizeof(nvn_geo_pack_job) + sizeof(nvn_geo_lean_job) + 32 + 20 + 15 * 255
        + (ids ? words * 4 + id_runs * (sizeof(nvn_geo_capture) + 8) : 0);
    if (groups > UINT32_MAX || total > (256ull << 20) || np > UINT32_MAX) {
        free(order); free(ids);
        if (may_wait && !geo_split(pr, dw0 ? &j->dw : NULL, dw0 ? NULL : &j->di, count, instances, first_instance, primitive_base))
            MLOG("[RED] geometry draw needs %llu MiB of scratch, above the 256 MiB bound", (unsigned long long)(total >> 20));
        return may_wait ? 0 : -1;
    }
    // the GPU-only regions in the private geometry scratch pool (geo_big_take), the ones the CPU writes in the shared arena
    { uint64_t b0 = 0;
        #define GEO_BIG(N, G) do { b0 = (b0 + 255) & ~255ull; (G) = b0; b0 += (N); } while (0)
        GEO_BIG(input_size, j->input); GEO_BIG(output_size, j->output); GEO_BIG(raw_size, j->raw); GEO_BIG(packed_size, j->packed); GEO_BIG(count_size, j->cnt);
        #undef GEO_BIG
        // Hoisting saves encoder switches on small draws; stop hoisting instead of allocating another large private scratch block (and wiring it in res_commit) for a draw that can reuse the submission's existing block after geo_big_reset.
        if (!may_wait && !geo_big_fits(b0)) { free(order); free(ids); return 0; }
        uint64_t big = geo_big_take(b0); j->input += big; j->output += big; j->raw += big; j->packed += big; j->cnt += big; }
    total -= input_size + output_size + raw_size + packed_size + count_size;
    id<MTLBuffer> scratch; size_t off = arena_alloc((size_t)total, &scratch);
    uint8_t *cpu = (uint8_t *)scratch.contents + off; uint64_t gpu = scratch.gpuAddress + off;
    size_t used = 0;
    #define GEO_ALLOC(N, G, P) do { used = (used + 255) & ~(size_t)255; (G) = gpu + used; (P) = cpu + used; used += (size_t)(N); } while (0)
    void *pmap, *pcapture_ix, *pinfo, *pcapture_info, *pargs, *pjob, *plean_job;
    GEO_ALLOC(words * 4, j->map, pmap); GEO_ALLOC(nu * 4, j->capture_ix, pcapture_ix); GEO_ALLOC(32, j->info, pinfo); GEO_ALLOC(sizeof(nvn_geo_capture), j->capture_info, pcapture_info);
    GEO_ALLOC(20, j->args, pargs); GEO_ALLOC(sizeof(nvn_geo_pack_job), j->job, pjob);
    GEO_ALLOC(sizeof(nvn_geo_lean_job), j->lean_job, plean_job);
    void *pcompact = NULL, *pruns = NULL; uint64_t run_gpu = 0; j->compact_map = 0; j->runs = NULL; j->nruns = 0;
    if (ids) { GEO_ALLOC(words * 4, j->compact_map, pcompact); GEO_ALLOC(id_runs * 8, run_gpu, pruns); GEO_ALLOC(id_runs * sizeof(nvn_geo_capture), j->capture_info, pcapture_info); }
    #undef GEO_ALLOC
    if (used > total) MDIE("geometry scratch size accounting");
    size_t unique_count = 0;
    if(cached){memcpy(pmap,cached->data+raw_n,words*4);unique_count=cached->unique;memcpy(pcapture_ix,cached->data+raw_n+words*4,unique_count*4);}
    else {
      nvn_geo_assemble(prim, order, count, restart, restart_index, pmap, words);
      for (size_t i = 0; i < words; i++) ((uint32_t *)pmap)[i] -= lo;
      if (di0) {
        unique_count = geo_capture_unique(order, count, restart, restart_index, lo, span, pcapture_ix, nu);
        if (unique_count == SIZE_MAX) { free(order); free(ids); MLOG("[RED] geometry capture indices exceed their range or allocation"); return 0; }
      }
      if(keep)geo_ix_put(&ixkey,source,raw_n,lo,hi,nu,pmap,words,pcapture_ix,unique_count);
    }
    free(order);
    // geometry_counts.y is the guest primitive base, independent of local maps.
    uint32_t vi[8] = {(uint32_t)cspan, (uint32_t)instances, 0, 0, (uint32_t)np, primitive_base, 0, 0}; memcpy(pinfo, vi, 32);
    nvn_geo_capture capture_info = {j->input, 0, {(uint32_t)first, (uint32_t)cspan, first_instance, (uint32_t)instances}, MAX(record, 1u), {0}};
    for (int k = 0; k < GEO_CAPTURE_WORDS; k++) capture_info.slot[k] = lean ? gs->geo_slot[k] : (int16_t)k;
    if (ids) {   // a capture_info per run of IDs: a record's address is (vertex ID - info[0]) words on, so info[0] = the run's first ID less its position (in vertex IDs, with the base vertex)
        if (!nvn_geo_compact_map(pmap, words, lo, ids, id_n, pcompact)) MDIE("geometry capture: a mapped vertex is not in the unique list");
        uint32_t *rp = pruns; nvn_geo_capture *cp = pcapture_info; size_t r = 0;
        for (size_t i = 0; i < id_n; r++) { size_t e = i + 1; while (e < id_n && ids[e] == ids[e - 1] + 1) e++;
            rp[2 * r] = (uint32_t)i; rp[2 * r + 1] = (uint32_t)(e - i); capture_info.info[0] = (uint32_t)((int64_t)first + (ids[i] - lo) - (int64_t)i); cp[r] = capture_info; i = e; }
        j->runs = rp; j->nruns = r;
        static int nl; if (nl++ < 4) MLOG("geometry capture of %zu vertices in %zu runs over a range of %llu: %llu KB instead of %llu MB", id_n, r, (unsigned long long)span, (unsigned long long)(input_size >> 10), (unsigned long long)((span * instances * record * 4) >> 20));
        free(ids); ids = NULL;
    } else
    memcpy(pcapture_info, &capture_info, sizeof capture_info);
    memset(pargs, 0, 20);
    nvn_geo_pack_job pj = {j->raw, j->packed, j->args, (uint32_t)groups, gs->geo_index_stride, gs->geo_output, (uint32_t)(packed_size / 4), j->cnt};
    memcpy(pjob, &pj, sizeof pj);
    nvn_geo_lean_job lj = {j->raw, j->output, j->map, j->packed, j->args, (uint32_t)groups, gs->geo_index_stride,
                          (uint32_t)first, first_instance, (uint32_t)(packed_size / 4), (uint32_t)first};
    memcpy(plean_job, &lj, sizeof lj);
    j->lean = lean != nil; j->capture_words = record;
    j->direct_count = lean && topology == 3 ? (uint32_t)(np * 3) : 0;
    j->gs = gs; j->reader = lean ? vs : reader; j->capture = capture; j->dw.instances = instances; j->di.instances = instances;
    j->vertex_range = (p_draw){.first = (int32_t)first, .count = (int32_t)span, .instances = instances, .base_instance = (int32_t)first_instance};
    j->first_instance = first_instance; j->groups = (uint32_t)groups; j->emits = emits; j->np = np; j->unique_count = unique_count; j->nu = nu; j->packed_size = packed_size;
    for (int i = 0; i < gs->rf.nb; i++) {
        const nvn_rbind *b = &gs->rf.b[i];
        if (b->kind == NVN_RB_SBUFP && b->rw && b->reg < 16 && S.ssbo[2][b->reg].addr)
            sbw_note(S.ssbo[2][b->reg].addr, S.ssbo[2][b->reg].size, SBW_GPU);
    }
    if (may_wait) vbuf_prepare(NULL, NULL, NULL);   // the run's captures bind later (geo_capture_one), so their streams are not bounded by their draws' ranges
    return 1;
}
// The index compaction's pipelines: count, parallel scan, write, fused small draw, legacy scan (geo_pack.metal); NULL when they cannot be built (logged)
static id<MTLComputePipelineState> __strong *geo_pack_psos(void) {
    static id<MTLComputePipelineState> pack[5];
    if (!pack[4]) { NSError *e = nil; id<MTLLibrary> lib = host_lib("geo_pack", &e);
        const char *fn[5] = {"geo_pack_count", "geo_pack_scan", "geo_pack_write", "geo_pack_small", "geo_pack_scan_legacy"};
        for (int i = 0; i < 5 && lib; i++) if (!(pack[i] = dev_cps([lib newFunctionWithName:@(fn[i])], &e))) break;
        if (!pack[4]) { for (int i = 0; i < 5; i++) pack[i] = nil; MLOG("[RED] geometry index compaction: %s", e.localizedDescription.UTF8String); return NULL; } }
    return pack;
}
// A geometry stage fed by the GPU: a tessellated draw's triangles (nvn_tess.inc), as many as its expansion kernel listed. The CPU knows only an upper bound,
// so the job's scratch is sized for max_tris; the geometry kernel's primitive count (the info block's GeometryCounts.x, which bounds its threads), the
// compaction's group count (the pack job's groups) and both dispatches' threadgroup counts are written on the GPU from the list's vertex count (nvn_tess.inc
// dm_tess_geo). The domain's capture writes one full record per listed vertex, and the kernel reads triangle t from records 3t .. 3t + 2 through an identity
// map. No CPU primitive assembly and no lean kernel (its raster stage draws the vertex stage again, which here is the list's domain draw).
// geo_gpu_kernels: the triangle kernel and its reader for the program's geometry shader, and the scratch bytes each triangle takes; 0 when there is none
static uint64_t geo_gpu_kernels(NvProg *pr, NvShader *__strong *gs_out, NvShader *__strong *reader_out) {
    NvShader *base = pr->sh[2]; int topology = nvn_geo_topology(4);
    if (!base || !base->geo_vertices || topology < 0) return 0;
    if (!(base->geo_bg_tried >> topology & 1)) {
        base->geo_bg_tried |= 1 << topology;
        base->geo_bg_v[topology] = shader_get_z([NSString stringWithFormat:@"%.16s_bg%d", base->key, topology], 2, 0);
    }
    NvShader *gs = base->geo_bg_v[topology], *reader = geo_reader_get(base);
    if (!gs || !reader) return 0;
    if (!gs->geo_pso) { NSError *e = nil; gs->geo_pso = dev_cps(fn_dev(gs->fn), &e);
        if (!gs->geo_pso) { MLOG("[RED] geometry compute %s: %s", gs->key, e.localizedDescription.UTF8String); return 0; } }
    if (gs->geo_pso.maxTotalThreadsPerThreadgroup < 32) return 0;
    *gs_out = gs; *reader_out = reader;
    uint64_t inv = MAX(gs->geo_invocations, 1u), emits = gs->geo_index_stride ? gs->geo_vertices : 0, words = gs->geo_output == 7 ? 3 : gs->geo_output == 6 ? 2 : 1;
    return 3ull * GEO_CAPTURE_WORDS * 4 + inv * (emits ? emits * gs->geo_stride * 4 + gs->geo_index_stride * 4 + emits * words * 4 + 5 : 0);
}
static uint64_t g_geo_iota, g_geo_iota_n;   // the identity map (0, 1, 2, ...), grown on demand and kept
static int geo_iota_ensure(uint64_t nv) {
    if (g_geo_iota_n >= nv) return 1;
    static NSMutableArray<id<MTLBuffer>> *maps; uint64_t n = MAX(nv, 3ull << 16);
    id<MTLBuffer> b = [g_dev newBufferWithLength:n * 4 options:MTLResourceStorageModeShared];
    if (!b) return 0;
    uint32_t *p = b.contents; for (uint64_t i = 0; i < n; i++) p[i] = (uint32_t)i;
    if (!maps) maps = [NSMutableArray array];
    [maps addObject:b]; res_add(b); g_geo_iota = b.gpuAddress; g_geo_iota_n = n;   // older, smaller ones are kept (and resident): work in flight may still read them
    return 1;
}
static int geo_prep_gpu(NvProg *pr, NvShader *vs, NvShader *gs, NvShader *reader, uint32_t max_tris, uint32_t first_instance, geo_job *j) {
    *j = (geo_job){.pr = pr, .vs = vs, .gs = gs, .reader = reader, .dw = {.prim = 4, .instances = 1, .base_instance = (int32_t)first_instance}};
    id<MTLRenderPipelineState> capture = geo_capture_pso(vs); if (!capture) return 0;
    uint64_t nv = 3ull * max_tris, inv = MAX(gs->geo_invocations, 1u), groups = (uint64_t)max_tris * inv;
    if (!max_tris || groups > UINT32_MAX || !geo_iota_ensure(nv)) return 0;
    uint32_t emits = gs->geo_index_stride ? gs->geo_vertices : 0;
    uint64_t input_size = nv * GEO_CAPTURE_WORDS * 4;
    uint64_t output_size = emits ? groups * emits * gs->geo_stride * 4 : 4;
    uint64_t raw_size = emits ? groups * gs->geo_index_stride * 4 : 4;
    uint64_t packed_size = emits ? groups * emits * (gs->geo_output == 7 ? 3 : gs->geo_output == 6 ? 2 : 1) * 4 : 4;
    uint64_t count_size = emits ? (groups + (groups + 63) / 64) * 4 : 4;
    uint64_t total = input_size + output_size + raw_size + packed_size + count_size + 32 + sizeof(nvn_geo_capture) + 20 + sizeof(nvn_geo_pack_job) + 32 + 10 * 255;
    if (total > (256ull << 20)) return 0;
    { uint64_t b0 = 0;
        #define GEO_BIG(N, G) do { b0 = (b0 + 255) & ~255ull; (G) = b0; b0 += (N); } while (0)
        GEO_BIG(input_size, j->input); GEO_BIG(output_size, j->output); GEO_BIG(raw_size, j->raw); GEO_BIG(packed_size, j->packed); GEO_BIG(count_size, j->cnt);
        #undef GEO_BIG
        uint64_t big = geo_big_take(b0); j->input += big; j->output += big; j->raw += big; j->packed += big; j->cnt += big; }
    total -= input_size + output_size + raw_size + packed_size + count_size;
    id<MTLBuffer> scratch; size_t off = arena_alloc((size_t)total, &scratch);
    uint8_t *cpu = (uint8_t *)scratch.contents + off; uint64_t gpu = scratch.gpuAddress + off;
    size_t used = 0;
    #define GEO_ALLOC(N, G, P) do { used = (used + 255) & ~(size_t)255; (G) = gpu + used; (P) = cpu + used; used += (size_t)(N); } while (0)
    void *pinfo, *pcapture_info, *pargs, *pjob, *pdisp; uint64_t disp;
    GEO_ALLOC(32, j->info, pinfo); GEO_ALLOC(sizeof(nvn_geo_capture), j->capture_info, pcapture_info); GEO_ALLOC(20, j->args, pargs);
    GEO_ALLOC(sizeof(nvn_geo_pack_job), j->job, pjob); GEO_ALLOC(32, disp, pdisp);
    #undef GEO_ALLOC
    if (used > total) MDIE("geometry scratch size accounting (GPU count)");
    uint32_t vi[8] = {(uint32_t)nv, 1, 0, 0, 0, 0, 0, 0}; memcpy(pinfo, vi, 32);   // GeometryCounts.x, the primitive count, comes from the GPU (dm_tess_geo)
    nvn_geo_capture ci = {j->input, 0, {0, (uint32_t)nv, first_instance, 1}, GEO_CAPTURE_WORDS, {0}};
    for (int k = 0; k < GEO_CAPTURE_WORDS; k++) ci.slot[k] = (int16_t)k;
    memcpy(pcapture_info, &ci, sizeof ci);
    memset(pargs, 0, 20); memset(pdisp, 0, 32);
    nvn_geo_pack_job pj = {j->raw, j->packed, j->args, 0, gs->geo_index_stride, gs->geo_output, (uint32_t)(packed_size / 4), j->cnt};   // groups from the GPU (dm_tess_geo)
    memcpy(pjob, &pj, sizeof pj);
    j->map = g_geo_iota; j->capture = capture; j->capture_words = GEO_CAPTURE_WORDS; j->first_instance = first_instance;
    j->groups = (uint32_t)groups; j->emits = emits; j->np = max_tris; j->packed_size = packed_size;
    j->gs_dispatch = disp; j->pack_dispatch = disp + 16;
    for (int i = 0; i < gs->rf.nb; i++) {
        const nvn_rbind *b = &gs->rf.b[i];
        if (b->kind == NVN_RB_SBUFP && b->rw && b->reg < 16 && S.ssbo[2][b->reg].addr) sbw_note(S.ssbo[2][b->reg].addr, S.ssbo[2][b->reg].size, SBW_GPU);
    }
    return 1;
}
// Its geometry kernel and compaction, with the threadgroup counts the GPU wrote, in an open compute encoder after its capture
static void geo_gs_gpu(id<MTL4ComputeCommandEncoder> ce, const geo_job *j, id<MTLComputePipelineState> __strong *pack) {
    g_draw_binst = j->first_instance;
    g_geo_bind[0] = j->input; g_geo_bind[1] = j->output; g_geo_bind[2] = j->raw; g_geo_bind[3] = j->info; g_geo_bind[4] = j->map;
    args_dirty_all(); encode_args(ce, j->gs, 2, 0); enc_c_pso(ce, j->gs->geo_pso);
    enc_c_dispatch_indirect(ce, j->gs_dispatch, MTLSizeMake(32, 1, 1));
    swrite_note(j->pr); udc_note_draw(j->pr, 0); g_wr_epoch++; g_wr_tracked++; g_mdx_epoch++;
    if (!j->emits) return;
    for (int stage = 0; stage < 3; stage++) {
        [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        enc_c_pso(ce, pack[stage]); enc_c_args(ce, j->job, 0);
        if (stage == 1) enc_c_dispatch(ce, MTLSizeMake(1, 1, 1), MTLSizeMake(128, 1, 1));
        else enc_c_dispatch_indirect(ce, j->pack_dispatch, MTLSizeMake(64, 1, 1));
    }
}
static void geo_capture_one(id<MTL4RenderCommandEncoder> re, const geo_job *j) {
    if (!j->capture_words) return;
    g_draw_binst = j->first_instance;
    memset(g_vbuf_need, 0, sizeof g_vbuf_need);   // a later draw's bounds do not apply here (geo_prepare)
    enc_r_pso(re, j->capture);
    {   // the capture shares its encoder with the job's other stages, which read what it writes: it is not skipped alone, and the stream's slot keeps an earlier buffer
        int bad = bind_vbufs(re, &j->vs->rf, NULL, NULL);
        if (bad >= 0) RED_ONCE(160, "vertex stream %d's buffer %#llx is in no memory pool; a geometry capture reads the buffer bound before", bad, (unsigned long long)S.vbuf[bad].address);
    }
    vconv_bind(re, j->vs, 1, &j->vertex_range, NULL);
    args_dirty_all(); encode_args(re, j->vs, 0, 1); enc_r_vbuf(re, 13, j->capture_info);
    if (j->nruns) for (size_t r = 0; r < j->nruns; r++) {
        if (r) enc_r_vbuf(re, 13, j->capture_info + r * sizeof(nvn_geo_capture));
        enc_r_draw_indexed(re, MTLPrimitiveTypePoint, j->runs[2 * r + 1], MTLIndexTypeUInt32, j->capture_ix + (uint64_t)j->runs[2 * r] * 4, (j->nu - j->runs[2 * r]) * 4, j->di.instances, j->di.base_vertex, j->first_instance);
    }
    else if (j->has_di) enc_r_draw_indexed(re, MTLPrimitiveTypePoint, j->unique_count, MTLIndexTypeUInt32, j->capture_ix, j->nu * 4, j->di.instances, j->di.base_vertex, j->first_instance);
    else enc_r_draw_instanced(re, MTLPrimitiveTypePoint, j->dw.first, j->dw.count, j->dw.instances, j->first_instance);
}
static void geo_gs_one(id<MTL4ComputeCommandEncoder> ce, const geo_job *j) {
    g_draw_binst = j->first_instance;
    g_geo_bind[0] = j->input; g_geo_bind[1] = j->output; g_geo_bind[2] = j->raw; g_geo_bind[3] = j->info; g_geo_bind[4] = j->compact_map ? j->compact_map : j->map;
    args_dirty_all(); encode_args(ce, j->gs, 2, 0); enc_c_pso(ce, j->gs->geo_pso);
    enc_c_dispatch(ce, MTLSizeMake((j->np + 31) / 32, j->dw.instances, j->gs->geo_invocations), MTLSizeMake(32, 1, 1));
    if (j->lean) {
        [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        enc_c_args(ce, j->lean_job, 0); enc_c_pso(ce, g_geo_lean_k[j->direct_count ? 2 : 0]);
        enc_c_dispatch(ce, MTLSizeMake((j->groups + 63) / 64, 1, 1), MTLSizeMake(64, 1, 1));
    }
    // its guest storage writes are noted (geo_prep, encode_args), so a drain's list of later writes holds them (g_wr_tracked, drw_valid)
    swrite_note(j->pr); udc_note_draw(j->pr, 0); g_wr_epoch++; g_wr_tracked++; g_mdx_epoch++;
}
static void geo_raster(const geo_job *j, int last_in_run) {
    g_geo_bind[1] = j->output;
    if (S.tf_on) tf_geometry(j->reader, j->packed, j->args, j->gs->geo_output == 1 ? 1 : j->gs->geo_output == 6 ? 2 : 3, j->first_instance);
    if (S.rast_discard || !j->emits) { if (last_in_run && g_enc_geo_nocolor) rp_end(); return; }
    NvProg *pr = j->pr, *raster = pr->geo_raster;
    if (!raster || raster->sh[0] != j->reader || raster->sh[1] != pr->sh[1]) {
        raster = [NvProg new]; raster->sh[0] = j->reader; raster->sh[1] = pr->sh[1]; pr->geo_raster = raster;
    }
    g_geo_vrange = j->lean ? &j->vertex_range : NULL; g_geo_count = j->direct_count;
    g_geo_program = raster; g_geo_indices = j->packed; g_geo_index_bytes = j->packed_size; g_geo_args = j->args;
    g_geo_omit_colors = !(j->reader->layer_out) && geo_color_omit();
    if (g_geo_omit_colors) g_geo_color_omits++;
    args_dirty_all();
    p_draw synthetic = {.prim = j->gs->geo_output == 1 ? 0 : j->gs->geo_output == 6 ? 1 : 4, .count = 3, .instances = 1, .base_instance = (int32_t)j->first_instance};
    draw(&synthetic, NULL);
    g_geo_omit_colors = 0; g_geo_program = nil; g_geo_vrange = NULL; g_geo_count = 0; args_dirty_all();
    // Ordinary draws may enable color writes, so they must open their own pass.
    if (last_in_run && g_enc_geo_nocolor) rp_end();
    static int once; if (!once++) MLOG("geometry compute: vertex %s, geometry %s, %llu input primitives, %d instances", j->vs->key, j->gs->key, (unsigned long long)j->np, j->dw.instances);
}
// Query reports/resets remain at their original places in raster replay. Each
// queried draw selects a separate visibility slot in the shared depth pass;
// vertex capture and GS compute do not contribute raster samples to a query.
static int geo_run_passes(uint32_t op, const void *a) {
    // Feedback offsets and saved counts change at their original replay point.
    if (op == OP_TF_STATE || op == OP_TF_BIND) return 0;
    if (op == OP_REPORT_COUNTER) {
        uint64_t ad; memcpy(&ad, (const uint8_t *)a + 8, 8);
        sbw_note(ad, 16, SBW_REPORT); return 1;
    }
    if (op == OP_REPORT_VALUE) { const p_report_value *rv = a; sbw_note(rv->addr, 16, SBW_REPORT); return 1; }
    if (op == OP_RESET_COUNTER) return 1;
    if (op == OP_SIGNAL_EVENT) return 1;
    return state_op(op, a);
}
static int geo_run_walk(id<MTL4RenderCommandEncoder> re) {
    int n = 1;
    if (!geo_hoist_on() || S.tf_on || g_geo_split_depth || !g_exec_next || g_ret_n > 8) return n;
    typeof(S) s0 = S; typeof(R) r0 = R; int pd = g_pso_dirty, dd = g_dss_dirty;
    op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n}; memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    const uint8_t *p; op_hdr h; const void *a;
    static geo_run_access run;   // 128 KiB: not on the stack
    run.w.n = run.r.n = run.unknown = 0; geo_run_note(&run, &g_geo_run[0].access);
    for (int guard = 0; guard < 10000 && n < GEO_RUN && op_next(&cur, &p, &h, &a); guard++) {
        if (geo_run_passes(h.op, a)) continue;
        if (h.op != OP_DRAW && h.op != OP_DRAW_IDX) break;
        p_draw dt; p_draw_idx it;
        const p_draw *dw = h.op == OP_DRAW ? draw_rec(a, h.size, &dt) : NULL;
        const p_draw_idx *di = h.op == OP_DRAW_IDX ? draw_idx_rec(a, h.size, &it) : NULL;
        if ((dw && dw->mdi_cnt) || (di && di->mdi_cnt)) break;
        NvProg *pr = S.prog ? prog_get(S.prog) : nil;
        if (!pr || !pr->sh[2] || !pr->sh[2]->geo_vertices) break;
        int why = GCP_INDEX;   // restart-enabled draws need an index proof at their own position
        if (!di || !S.restart.on) {
            if (geo_mesh_fn(pr, dw, di)) break;
            why = g_geo_why;
        }
        int r = geo_prep(pr, dw, di, &g_geo_run[n], 0, 0);
        if (r <= 0) break;
        if (g_nlc && ((g_geo_run[n].capture_words && lc_stage_conflicts(g_geo_run[n].vs, 0)) || lc_stage_conflicts(g_geo_run[n].gs, 2))) break;
        g_geo_run[n].why = why;
        if (geo_run_conflict(&run, &g_geo_run[n].access)) { g_geo_dependency_splits++; break; }
        geo_run_note(&run, &g_geo_run[n].access);
        g_geo_run[n].op = p;
        geo_capture_one(re, &g_geo_run[n]);
        n++;
    }
    S = s0; R = r0; g_pso_dirty = pd; g_dss_dirty = dd; state_restore_caches(); prog_resolve();
    return n;
}
static __attribute__((noinline)) void geo_draw_compute(__unsafe_unretained NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base);
static void geo_draw(__unsafe_unretained NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base) { cp_stamp start = cp_begin(); geo_draw_(pr, dw0, di0, primitive_base); cp_end(6, start); }
static void geo_draw_(__unsafe_unretained NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base) {
    for (int i = 1; i < g_geo_nrun; i++) if (g_geo_run[i].op && g_geo_run[i].op == g_exec_cur) {
        g_geo_run[i].op = NULL; gcp_count(pr, g_geo_run[i].why); geo_raster(&g_geo_run[i], i == g_geo_nrun - 1); return;
    }
    g_geo_nrun = 0;
    if (!g_geo_split_depth && geo_mesh_draw(pr, dw0, di0)) return;
    geo_draw_compute(pr, dw0, di0, primitive_base);
}
// GPU-side setup for indirect or GPU-written indexed geometry draws (list topologies, no primitive restart):
// avoids draining the GPU on the replay thread (mdi_wait) to read indirect counts or GPU-written index buffers on the CPU.
// Scratch stays inside the single 64 MiB private geo_big block; any draw that exceeds that budget zeroes its GPU draw and
// trips g_geo_gpu_stat[0], causing subsequent draws to fall back cleanly to CPU geo_prep (with geo_split).
static int g_geo_gpu_on = -1;
static int geo_gpu_on(void) {
    if (g_geo_gpu_on < 0) {
        const char *e = getenv("DM_NVN_GEOMETRY_GPU"), *w = getenv("DM_NVN_GEOMETRY_WAIT");
        g_geo_gpu_on = !(e && !strcmp(e, "0")) && !(w && !strcmp(w, "always"));
    }
    return g_geo_gpu_on;
}
static id<MTLBuffer> g_geo_gpu_stat;   // [0]: overflows, [1]: draws, [2]: max verts overflowed, [3]: max groups overflowed
static id<MTLComputePipelineState> __strong *geo_setup_psos(void) {
    static id<MTLComputePipelineState> setup[2]; static int failed;
    if (failed) return NULL;
    if (!setup[1]) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("geo_pack", &e);
        const char *fn[2] = {"geo_setup_ind", "geo_setup_idx"};
        for (int i = 0; i < 2 && lib; i++) if (!(setup[i] = dev_cps([lib newFunctionWithName:@(fn[i])], &e))) break;
        if (!setup[1]) { setup[0] = setup[1] = nil; failed = 1; MLOG("[RED] geometry GPU setup pipelines: %s", e.localizedDescription.UTF8String); return NULL; }
    }
    if (!g_geo_gpu_stat) {
        g_geo_gpu_stat = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        if (!g_geo_gpu_stat) { failed = 1; return NULL; }
        memset(g_geo_gpu_stat.contents, 0, 16);
        res_add(g_geo_gpu_stat);
    }
    return setup;
}
static int geo_report_pending(uint64_t lo, uint64_t n) {
    if (!n || lo > UINT64_MAX - n) return 0;
    if (g_hw_overflow_fence > g_done) return 1;
    if (!g_nhw_sub && g_done >= g_fence) return 0;
    if (index_report_pending(lo, n)) return 1;
    if (g_hw_virtual_fence > g_done) return nvn_sparse_read_alias(lo, lo + n);
    return nvn_sparse_backing_address_hits(lo, n, index_report_pending);
}
static int geo_draw_gpu(NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base) {
    if (!geo_gpu_on() || g_geo_split_depth) return 0;
    NvShader *vs = pr ? pr->sh[0] : nil, *base = pr ? pr->sh[2] : nil;
    if (!vs || !vs->geo_fn || !base || !base->geo_vertices || pr->sh[3] || pr->sh[4]) return 0;
    int prim = dw0 ? dw0->prim : di0->prim;
    if (!(prim == 0 || prim == 1 || prim == 4 || prim == 10 || prim == 12)) return 0;
    int topology = nvn_geo_topology(prim), width = nvn_geo_width(topology);
    if (topology < 0 || !width) return 0;
    uint64_t ind = dw0 ? dw0->ind : di0->ind;
    if ((di0 && S.restart.on) || (ind && S.tf_on)) return 0;
    if (ind && geo_report_pending(ind, dw0 ? 16 : 20)) return 0;
    if (!ind && di0 && di0->count > 0 && di0->itype >= 0 && di0->itype <= 2
        && geo_report_pending(di0->ibuf, (uint64_t)di0->count << di0->itype)) return 0;
    int need = (ind && geo_cpu_hazard(ind, dw0 ? 16 : 20))
            || (!ind && di0 && di0->count > 0 && di0->itype >= 0 && di0->itype <= 2
                && geo_index_wait(di0->ibuf, (uint64_t)di0->count << di0->itype));
    if (!need) return 0;
    for (int v = 0; v < vs->rf.nv; v++) {
        int a = vs->rf.v[v].nvn;
        if (a < S.nattr && vconv_wanted(&vs->rf, v, NULL, 0)) return 0;
    }
    if (di0 && ((prog_swrites(pr) & 1) || di0->itype < 0 || di0->itype > 2 || (di0->ibuf & ((1u << di0->itype) - 1)))) return 0;
    uint64_t cap_slots = di0 ? (di0->itype == 0 ? 256ull : di0->itype == 1 ? 65536ull : UINT32_MAX) : 0;
    for (unsigned m = vs_streams(&vs->rf); m; m &= m - 1) {
        int st = __builtin_ctz(m);
        uint64_t va = S.vbuf[st].address, vsz = S.vbuf[st].size;
        if (!va) continue;
        if ((va & 3) && vsz) return 0;
        void *vmb; uint64_t vmo = 0, vgpu = 0;
        if (!mtl_gpu_addr(va, vsz ? vsz : 1, &vmb, &vmo, &vgpu)) return 0;
        if (di0 && !ind && !S.stream[st].divisor && S.stream[st].stride && vsz) {
            uint64_t vcnt = (vsz + S.stream[st].stride - 1) / S.stream[st].stride;
            if (di0->base_vertex >= 0 && (uint64_t)di0->base_vertex < vcnt) vcnt -= (uint64_t)di0->base_vertex;
            if (vcnt < cap_slots) cap_slots = vcnt;
        }
    }
    uint64_t ind_gpu = 0, ib_gpu = 0, ib_len = 0;
    if (ind) {
        void *amb; uint64_t amo = 0;
        if ((ind & 3) || !mtl_gpu_addr(ind, dw0 ? 16 : 20, &amb, &amo, &ind_gpu)) return 0;
    }
    if (di0) {
        void *imb; uint64_t imo = 0;
        uint64_t need_bytes = ind ? MTL_LEN_UNKNOWN : ((uint64_t)di0->count << di0->itype);
        if (!mtl_gpu_addr_len(di0->ibuf, need_bytes, &imb, &imo, &ib_gpu, &ib_len)) return 0;
        if ((ib_len >> di0->itype) == 0) return 0;
    }
    id<MTLComputePipelineState> __strong *setup = geo_setup_psos();
    id<MTLComputePipelineState> __strong *pack = geo_pack_psos();
    if (!setup || !pack) return 0;
    const volatile uint32_t *st = (const volatile uint32_t *)g_geo_gpu_stat.contents;
    if (st[0]) {
        static int logged_over;
        if (!logged_over++) MLOG("geometry GPU setup: earlier draw exceeded scratch budget (over=%u, need_v=%u, need_g=%u); falling back to CPU wait", st[0], st[2], st[3]);
        return 0;
    }
    if (!(base->geo_bg_tried >> topology & 1)) {
        base->geo_bg_tried |= 1 << topology;
        base->geo_bg_v[topology] = shader_get_z([NSString stringWithFormat:@"%.16s_bg%d", base->key, topology], 2, 0);
    }
    NvShader *gs = base->geo_bg_v[topology], *reader = geo_reader_get(base);
    if (!gs || !reader) return 0;
    id<MTLRenderPipelineState> capture = geo_capture_pso(vs); if (!capture) return 0;
    if (!gs->geo_pso) { NSError *e = nil; gs->geo_pso = dev_cps(fn_dev(gs->fn), &e);
        if (!gs->geo_pso) { MLOG("[RED] geometry compute %s: %s", gs->key, e.localizedDescription.UTF8String); return 0; } }
    if (gs->geo_pso.maxTotalThreadsPerThreadgroup < 32) return 0;

    static const uint64_t GEO_GPU_BUDGET = 60ull << 20;   // fits inside geo_big_take's single 64 MiB private block
    uint64_t inv = MAX(gs->geo_invocations, 1u);
    uint32_t emits = gs->geo_index_stride ? gs->geo_vertices : 0;
    uint64_t out_words = gs->geo_output == 7 ? 3 : gs->geo_output == 6 ? 2 : 1;
    uint64_t per_v = GEO_CAPTURE_WORDS * 4;
    uint64_t per_group = emits ? ((uint64_t)emits * (gs->geo_stride + out_words) + gs->geo_index_stride) * 4 + 5 : 0;
    uint64_t max_verts = 0, max_groups = 0, max_words = 0;
    uint32_t direct_cnt = 0, direct_inst = 1, direct_binst = 0; int32_t direct_bvert = 0;
    if (!di0) {
        uint64_t per_pi = (uint64_t)width * per_v + inv * per_group;
        uint64_t max_pi = (GEO_GPU_BUDGET - 4096) / per_pi;
        if (max_pi > (1ull << 22) / (uint64_t)width) max_pi = (1ull << 22) / (uint64_t)width;
        if (max_pi > 0xffffff00ull / inv) max_pi = 0xffffff00ull / inv;
        if (!max_pi) return 0;
        max_verts = max_pi * (uint64_t)width; max_words = max_verts; max_groups = max_pi * inv;
        if (!geo_iota_ensure(max_words)) return 0;
    } else if (!ind) {
        int count = di0->count, instances = di0->instances ? di0->instances : 1;
        if (count <= 0 || instances < 0 || count > (1 << 22)) return 0;
        uint64_t np = (uint64_t)count / (uint64_t)width, words = np * (uint64_t)width, groups = np * (uint64_t)instances * inv;
        if (!np || groups > 0xffffff00ull) return 0;
        uint64_t exact_gs = (emits ? groups * per_group + 512 : 64) + words * 4 + 4096;
        if (exact_gs >= GEO_GPU_BUDGET - per_v) return 0;
        uint64_t avail_v = (GEO_GPU_BUDGET - exact_gs) / per_v;
        uint64_t want_v = cap_slots <= avail_v / (uint64_t)instances ? cap_slots * (uint64_t)instances : avail_v;
        if (!want_v) return 0;
        max_verts = MIN(want_v, 1ull << 22); max_words = words; max_groups = groups;
        direct_cnt = (uint32_t)count; direct_inst = (uint32_t)instances; direct_bvert = di0->base_vertex; direct_binst = (uint32_t)di0->base_instance;
    } else {
        uint64_t half = GEO_GPU_BUDGET / 2;
        uint64_t per_pi = (uint64_t)width * 4 + inv * per_group;
        uint64_t max_pi = (half - 4096) / per_pi;
        if (max_pi > (1ull << 22) / (uint64_t)width) max_pi = (1ull << 22) / (uint64_t)width;
        if (max_pi > 0xffffff00ull / inv) max_pi = 0xffffff00ull / inv;
        max_verts = MIN((half - 4096) / per_v, 1ull << 22);
        if (!max_pi || !max_verts) return 0;
        max_words = max_pi * (uint64_t)width; max_groups = max_pi * inv;
    }

    uint64_t input_size = MAX(max_verts * per_v, 4ull);
    uint64_t output_size = emits ? max_groups * emits * gs->geo_stride * 4 : 4;
    uint64_t raw_size = emits ? max_groups * gs->geo_index_stride * 4 : 4;
    uint64_t packed_size = emits ? max_groups * emits * out_words * 4 : 4;
    uint64_t count_size = emits ? (max_groups + (max_groups + 63) / 64) * 4 : 4;
    uint64_t map_size = di0 ? MAX(max_words * 4, 4ull) : 0;
    uint64_t big_total = input_size + output_size + raw_size + packed_size + count_size + map_size + 6 * 255;
    if (big_total > (256ull << 20)) return 0;

    geo_job j = {.pr = pr, .vs = vs, .gs = gs, .reader = reader, .capture = capture,
                 .first_instance = direct_binst, .groups = (uint32_t)max_groups, .emits = emits,
                 .packed_size = packed_size, .capture_words = GEO_CAPTURE_WORDS};
    { uint64_t b0 = 0;
        #define GEO_BIG(N, G) do { b0 = (b0 + 255) & ~255ull; (G) = b0; b0 += (N); } while (0)
        GEO_BIG(input_size, j.input); GEO_BIG(output_size, j.output); GEO_BIG(raw_size, j.raw); GEO_BIG(packed_size, j.packed); GEO_BIG(count_size, j.cnt);
        if (map_size) GEO_BIG(map_size, j.map);
        #undef GEO_BIG
        uint64_t big = geo_big_take(b0);
        j.input += big; j.output += big; j.raw += big; j.packed += big; j.cnt += big;
        j.map = map_size ? (j.map + big) : g_geo_iota; }

    size_t ctl_cap = 32 + sizeof(nvn_geo_capture) + 16 + 20 + sizeof(nvn_geo_pack_job) + 32 + sizeof(nvn_geo_setup) + 7 * 255;
    id<MTLBuffer> scratch; size_t off = arena_alloc(ctl_cap, &scratch);
    uint8_t *cpu = (uint8_t *)scratch.contents + off; uint64_t gpu = scratch.gpuAddress + off;
    size_t used = 0;
    #define GEO_ALLOC(N, G, P) do { used = (used + 255) & ~(size_t)255; (G) = gpu + used; (P) = cpu + used; used += (size_t)(N); } while (0)
    void *pinfo, *pcapture_info, *pcap_args, *pargs, *pjob, *pdisp, *psetup;
    uint64_t cap_args_gpu, disp_gpu, setup_gpu;
    GEO_ALLOC(32, j.info, pinfo); GEO_ALLOC(sizeof(nvn_geo_capture), j.capture_info, pcapture_info);
    GEO_ALLOC(16, cap_args_gpu, pcap_args); GEO_ALLOC(20, j.args, pargs);
    GEO_ALLOC(sizeof(nvn_geo_pack_job), j.job, pjob); GEO_ALLOC(32, disp_gpu, pdisp);
    GEO_ALLOC(sizeof(nvn_geo_setup), setup_gpu, psetup);
    #undef GEO_ALLOC
    if (used > ctl_cap) MDIE("geometry GPU setup scratch accounting");

    memset(pinfo, 0, 32); ((uint32_t *)pinfo)[5] = primitive_base;
    nvn_geo_capture ci = {j.input, 0, {0, 0, direct_binst, 0}, GEO_CAPTURE_WORDS, {0}};
    for (int k = 0; k < GEO_CAPTURE_WORDS; k++) ci.slot[k] = (int16_t)k;
    memcpy(pcapture_info, &ci, sizeof ci);
    memset(pcap_args, 0, 16);
    uint32_t init_args[5] = {0, 1, 0, 0, 0}; memcpy(pargs, init_args, sizeof init_args);
    nvn_geo_pack_job pj = {j.raw, j.packed, j.args, 0, gs->geo_index_stride, gs->geo_output, (uint32_t)(packed_size / 4), j.cnt};
    memcpy(pjob, &pj, sizeof pj);
    memset(pdisp, 0, 32);
    j.gs_dispatch = disp_gpu; j.pack_dispatch = disp_gpu + 16;

    nvn_geo_setup sr = {
        .ind = ind_gpu, .ibuf = ib_gpu, .map = di0 ? j.map : 0, .info = j.info,
        .cap_info = j.capture_info + 16, .cap_args = cap_args_gpu, .pack_job = j.job,
        .disp = disp_gpu, .stat = g_geo_gpu_stat.gpuAddress, .ib_elems = di0 ? (ib_len >> di0->itype) : 0,
        .width = (uint32_t)width, .inv = (uint32_t)inv, .prim_base = primitive_base,
        .max_verts = (uint32_t)max_verts, .max_groups = (uint32_t)max_groups, .max_words = (uint32_t)max_words,
        .count = direct_cnt, .instances = direct_inst, .base_vertex = direct_bvert, .base_inst = direct_binst,
        .itype = di0 ? (uint32_t)di0->itype : 0, .pad = 0
    };
    memcpy(psetup, &sr, sizeof sr);

    for (int i = 0; i < gs->rf.nb; i++) {
        const nvn_rbind *b = &gs->rf.b[i];
        if (b->kind == NVN_RB_SBUFP && b->rw && b->reg < 16 && S.ssbo[2][b->reg].addr) sbw_note(S.ssbo[2][b->reg].addr, S.ssbo[2][b->reg].size, SBW_GPU);
    }
    if (g_nlc) {
        lc_resolve_stage(vs, 0);
        if (g_nlc) lc_resolve_stage(gs, 2);
    }
    vbuf_prepare(NULL, NULL, NULL);
    if (g_blit) { enc_b_end(g_blit); g_blit = nil; }

    id<MTL4ComputeCommandEncoder> ce0 = enc_c_begin();
    if (!di0) {
        enc_c_pso(ce0, setup[0]); enc_c_args(ce0, setup_gpu, 0);
        enc_c_dispatch(ce0, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
    } else {
        NSUInteger tn = 256; while (tn > setup[1].maxTotalThreadsPerThreadgroup) tn >>= 1;
        enc_c_pso(ce0, setup[1]); enc_c_args(ce0, setup_gpu, 0);
        enc_c_dispatch(ce0, MTLSizeMake(1, 1, 1), MTLSizeMake(tn, 1, 1));
    }
    enc_c_end(ce0);

    MTL4RenderPassDescriptor *rd = [MTL4RenderPassDescriptor new]; rd.renderTargetWidth = rd.renderTargetHeight = rd.defaultRasterSampleCount = 1;
    id<MTL4RenderCommandEncoder> re = enc_r_begin(rd);
    g_draw_binst = j.first_instance;
    memset(g_vbuf_need, 0, sizeof g_vbuf_need);
    enc_r_pso(re, capture);
    {
        int bad = bind_vbufs(re, &vs->rf, NULL, NULL);
        if (bad >= 0) RED_ONCE(160, "vertex stream %d's buffer %#llx is in no memory pool; a geometry capture reads the buffer bound before", bad, (unsigned long long)S.vbuf[bad].address);
    }
    args_dirty_all(); encode_args(re, vs, 0, 1); enc_r_vbuf(re, 13, j.capture_info);
    enc_r_draw_indirect(re, MTLPrimitiveTypePoint, cap_args_gpu);
    enc_r_end(re);

    id<MTL4ComputeCommandEncoder> ce1 = enc_c_begin();
    geo_gs_gpu(ce1, &j, pack);
    enc_c_end(ce1);

    args_dirty_all(); g_enc_pso = nil; g_enc_dss = nil; g_ed.ok = 0;
    geo_raster(&j, 1);
    if (cp_on()) g_cp_geo_safe++;
    static int once;
    if (!once++) MLOG("geometry GPU setup: vertex %s, geometry %s, prim %d, %s (budget %llu verts, %llu groups)", vs->key, gs->key, prim, ind ? (di0 ? "indirect indexed" : "indirect arrays") : "indexed", (unsigned long long)max_verts, (unsigned long long)max_groups);
    return 1;
}
static __attribute__((noinline)) void geo_draw_compute(__unsafe_unretained NvProg *pr, const p_draw *dw0, const p_draw_idx *di0, uint32_t primitive_base) {
    gcp_count(pr, g_geo_split_depth ? GCP_SPLIT : g_geo_why);
    if (lc_sel_on()) { rp_end(); ubd_land(); lc_push(); }
    else { lc_land(); rp_flush(); rp_end(); ubd_land(); }
    geo_big_reset();   // enc_r_begin ends transform feedback and opens behind MTLStageAll -> MTLStageAll: earlier geometry draws are done
    // This is already an encoder boundary. Start earlier GPU work before the
    // CPU prepares the next run; retain sub_cut's deferral/fence safety gates.
    sub_cut();
    if (!g_geo_split_depth && geo_draw_gpu(pr, dw0, di0, primitive_base)) return;
    geo_job *j0 = &g_geo_run[0];
    if (geo_prep(pr, dw0, di0, j0, 1, primitive_base) <= 0) return;
    if (g_nlc) {
        if (j0->capture_words) lc_resolve_stage(j0->vs, 0);
        if (g_nlc) lc_resolve_stage(j0->gs, 2);
    }
    id<MTLComputePipelineState> __strong *pack = geo_pack_psos(); if (!pack) return;
    if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    MTL4RenderPassDescriptor *rd = [MTL4RenderPassDescriptor new]; rd.renderTargetWidth = rd.renderTargetHeight = rd.defaultRasterSampleCount = 1;
    id<MTL4RenderCommandEncoder> re = enc_r_begin(rd);
    geo_capture_one(re, j0);
    int n = g_geo_nrun = geo_run_walk(re);
    if (n > 1) { g_geo_hoisted += n - 1; g_geo_hoist_runs++; }
    enc_r_end(re);
    typeof(S) s0 = S; typeof(R) r0 = R; int pd = g_pso_dirty, dd = g_dss_dirty;
    op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n};
    if (n > 1) memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    id<MTL4ComputeCommandEncoder> ce = nil;
    int packs = 0;
    for (int i = 0; i < n; i++) {
        if (i) {
            const uint8_t *p; op_hdr h; const void *a;
            while (op_next(&cur, &p, &h, &a) && p != g_geo_run[i].op) state_op(h.op, a);
        }
        if (!ce) ce = enc_c_begin();
        geo_gs_one(ce, &g_geo_run[i]);
        packs += g_geo_run[i].emits != 0 && !g_geo_run[i].direct_count;
    }
    if (n > 1) { S = s0; R = r0; g_pso_dirty = pd; g_dss_dirty = dd; state_restore_caches(); prog_resolve(); }
    int small = 0;
    for (int i = 0; i < n; i++) if (g_geo_run[i].emits && !g_geo_run[i].direct_count && g_geo_run[i].groups <= 1024) small++;
    if (small) {
        if (!ce) ce = enc_c_begin();
        else [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        enc_c_pso(ce, pack[3]);
        for (int i = 0; i < n; i++) if (g_geo_run[i].emits && !g_geo_run[i].direct_count && g_geo_run[i].groups <= 1024) {
            enc_c_args(ce, g_geo_run[i].job, 0); enc_c_dispatch(ce, MTLSizeMake(1, 1, 1), MTLSizeMake(128, 1, 1)); g_geo_pack_small++;
        }
    }
    if (packs > small) for (int stage = 0; stage < 3; stage++) {
        if (!ce) ce = enc_c_begin();
        else [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        enc_c_pso(ce, pack[stage]);
        for (int i = 0; i < n; i++) if (g_geo_run[i].emits && !g_geo_run[i].direct_count && g_geo_run[i].groups > 1024) {
            enc_c_args(ce, g_geo_run[i].job, 0);
            enc_c_dispatch(ce, stage == 1 ? MTLSizeMake(1, 1, 1) : MTLSizeMake((g_geo_run[i].groups + 63) / 64, 1, 1), MTLSizeMake(stage == 1 ? 128 : 64, 1, 1));
            if (!stage) g_geo_pack_large++;
        }
    }
    for (int i = 0; i < n; i++) if (g_geo_run[i].lean && !g_geo_run[i].direct_count) {
        if (!ce) ce = enc_c_begin();
        else [ce barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        enc_c_pso(ce, g_geo_lean_k[1]); enc_c_args(ce, g_geo_run[i].lean_job, 0);
        enc_c_dispatch(ce, MTLSizeMake((g_geo_run[i].packed_size / 4 + 63) / 64, 1, 1), MTLSizeMake(64, 1, 1));
    }
    if (ce) enc_c_end(ce);
    args_dirty_all(); g_enc_pso = nil; g_enc_dss = nil; g_ed.ok = 0;
    geo_raster(j0, n == 1);
}
