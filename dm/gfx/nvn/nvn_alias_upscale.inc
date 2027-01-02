// Compressed/uncompressed storage aliases, copy_t2t, DLSS MetalFX temporal upscaling, batch clears, and pass splits (included by nvn_mtl.m).
// ---------- Compressed-alias pairs: a block-compressed texture and an uncompressed one over the same storage ----------
// On the Switch a texture of 8- or 16-byte texels, made at a BC texture's storage with its size in 4x4 blocks, is that texture's blocks: a write through either is a write of
// both. Here every NVN texture has a Metal texture of its own, and Metal can neither view a compressed format as an uncompressed one nor place the two formats' textures over the
// same bytes with a known layout, so the host keeps a pair's two textures equal by GPU copies, through a staging buffer (a blit copies between a buffer and either, not between the
// two). The pair is found through the registrations by storage address (g_bcp_idx). Every GPU write of a side goes into the other side's texture after it: a texture or buffer
// copy, a texture clear and a scissored zero clear at once; an image store of a dispatch or a draw (image_prepare: the image bindings the host binds), a render target (a compressed
// one is drawn through its shadow, bcrt_attach) and DrawTexture when the dispatch or the pass has ended (bcp_flush). Before a side is written, it is first filled from the other
// side when that one has a texture and the two have not been made equal since either texture was made (bcp_synced), so a write of a part of it keeps the rest. A side made as a GPU
// texture while the other one has a texture is filled from it (bcp_up_fill), and the CPU's bytes uploaded into a side from its storage go into the other side's texture
// (bcp_up_follow), both in the upload batch. The copies go into storage the CPU can read too (gsb_store), as the host's other GPU writes do. The compressed side is made when the
// uncompressed one is written (it is the side shaders sample); an uncompressed side follows only once it has a texture, and a copy into one that has none goes into the compressed
// texture instead and leaves it none (bc_alias_copy).
// Monster Jam Steel Titans 2 copies: Unreal's runtime virtual texture compresses 264x264 tiles to 66x66 RGBA32UI blocks in a compute shader and copies them into a 1386x1386
// RGBA32UI texture at the storage of its 5544x5544 BC3 tile cache (31 MB it does not make); the arena floor was black. Mortal Kombat 11 stores: BC3CompressTexture's compute shader
// writes 320x270 RGBA32UI blocks through an image over a 1280x1080 BC3 character portrait, which showed colourful static (PR #2802). The fills in the upload batch take the other
// side as the segments before left it: a side made and only read in the segment that wrote the other side reads the write before it (docs/reference/rendering.md). DM_NVN_BC_ALIAS=0
// turns pairs off, for an A/B test
static int bcp_on(void) {
    static int on = -1;
    if (on < 0) { const char *e = getenv("DM_NVN_BC_ALIAS"); on = !(e && !strcmp(e, "0")); if (!on) MLOG("DM_NVN_BC_ALIAS=0: textures aliasing compressed ones are written alone (diagnostic)"); }
    return on;
}
// A texture's side of a pair: its bytes a texel or a block (8 or 16), negated for a BC format; 0 for none
static int bcp_kind(const tex_t *t) {
    if (!t->mem || (t->d.target != NVN_TEXTURE_TARGET_2D && t->d.target != NVN_TEXTURE_TARGET_CUBEMAP && t->d.target != NVN_TEXTURE_TARGET_2D_ARRAY)
        || t->d.samples > 1 || (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET))) return 0;
    int bw = 0, bh = 0, b = nvn_fmt_bpb(t->d.format, &bw, &bh);
    if (b != 8 && b != 16) return 0;
    if (bw == 4 && bh == 4 && nvn_fmt_bc(t->d.format)) return -b;
    return bw == 1 && bh == 1 ? b : 0;
}
static int bcp_match(const tex_t *a, int ka, const tex_t *b, int kb) {   // a (side ka) and b (side kb) are the two sides of one pair
    if (!ka || ka + kb || a->mem != b->mem || a->serial == b->serial) return 0;
    const tex_t *bc = ka < 0 ? a : b, *u = ka < 0 ? b : a;
    if ((bc->d.width + 3) / 4 != u->d.width || (bc->d.height + 3) / 4 != u->d.height) return 0;
    if (bc->d.target == NVN_TEXTURE_TARGET_2D || u->d.target == NVN_TEXTURE_TARGET_2D) return bc->d.target == u->d.target;
    // The six faces of a compressed cubemap or layers of a compressed 2D array can be written through an uncompressed 2D array alias. Match the actual layout of the layers.
    if ((bc->d.target != NVN_TEXTURE_TARGET_CUBEMAP && bc->d.target != NVN_TEXTURE_TARGET_2D_ARRAY) || u->d.target != NVN_TEXTURE_TARGET_2D_ARRAY) return 0;
    if (bc->L.layers != u->L.layers || bc->d.levels != u->d.levels || bc->L.layer_size != u->L.layer_size || nvn_gob_order(&bc->d) != nvn_gob_order(&u->d)) return 0;
    for (unsigned l = 0; l < bc->d.levels; l++) {
        unsigned bh, bd, uh, ud;
        nvn_tex_level_tiles(&bc->d, l, &bh, &bd); nvn_tex_level_tiles(&u->d, l, &uh, &ud);
        if (bh != uh || bd != ud || nvn_tex_level_offset(&bc->d, l) != nvn_tex_level_offset(&u->d, l)
            || nvn_tex_level_gobs(&bc->d, l) != nvn_tex_level_gobs(&u->d, l)
            || (MAX(bc->d.width >> l, 1u) + 3) / 4 != MAX(u->d.width >> l, 1u)
            || (MAX(bc->d.height >> l, 1u) + 3) / 4 != MAX(u->d.height >> l, 1u)) return 0;
    }
    return 1;
}
// Where each texture ID sits in a registration index by storage address (g_bcp_idx, g_ua_reg): the address and the ID's index in that address's cell, so a registration finds
// its ID, or that it is absent, without walking the cell. An ID is in one cell at a time (the callers of bcp_idx / ua_reg_idx take it out of the old one first), and only those
// two functions change the cells, keeping their table up to date. KTGL (Age of Calamity) registers a texture into the next ID of a ring before every bind, up to 28,000 times a
// frame in battle, so a few textures gather thousands of IDs: walking the cell for each registration took about 78% of the game's main thread in a battle (ua_reg_idx) and
// another 15% (bcp_idx), at 17-23 fps with frames of 100-400 ms on an M3 Pro.
typedef struct { const void *mem; uint32_t idx; } id_pos;
typedef struct { id_pos *p; uint32_t n; } id_pos_tab;
static uint32_t id_pos_get(const id_pos_tab *tab, int id_, const void *mem) {   // caller holds the index's lock: the index the table gives for id_ at mem, or ~0u (check it against the cell)
    if (id_ < 0 || (uint32_t)id_ >= tab->n || tab->p[id_].mem != mem) return ~0u;
    return tab->p[id_].idx;
}
static void id_pos_set(id_pos_tab *tab, int id_, const void *mem, uint32_t idx) {   // caller holds the index's lock
    if (id_ < 0) return;
    if ((uint32_t)id_ >= tab->n) {
        uint32_t n = MAX(tab->n * 2, MAX((uint32_t)id_ + 1, 1024u));
        tab->p = realloc_or_die(tab->p, n * sizeof *tab->p, "registration positions by ID");
        memset(tab->p + tab->n, 0, (n - tab->n) * sizeof *tab->p);
        tab->n = n;
    }
    tab->p[id_] = (id_pos){mem, idx};
}
// Storage address and side → the registrations there that can be that side (bcp_kind): each one's ID and a copy of its texture, kept by mtl_reg_tex as an ID changes texture, and by treg_gone
// and a registration made again as its pool's storage goes and comes back. The sides are apart so that a registration or a lookup walks only the other side's: thousands of IDs of a
// ring (id_pos above) are all of one side. It replaced a walk of every registration for each copy into a candidate, which image stores would have
// taken after every dispatch writing an 8- or 16-byte image. Under its own leaf lock, so that a lookup needs no g_rmu: tex_mtl_ (a side made, bcp_up_fill) runs under g_rmu as often as not
typedef struct { int id; tex_t t; } bcp_ent;
typedef struct { uint32_t n, cap; bcp_ent e[]; } bcp_cell;
typedef struct { const void *mem; uint64_t bc; } bcp_side;   // bc: 1 the compressed side, 0 the uncompressed one
static nvn_hmap g_bcp_idx = {.klen = sizeof(bcp_side)};
static id_pos_tab g_bcp_pos;   // under g_bcp_lk
static os_unfair_lock g_bcp_lk = OS_UNFAIR_LOCK_INIT;
static bcp_ent *g_bcp_uncomp; static uint32_t g_nbcp_uncomp, g_cap_bcp_uncomp;   // flat list of registered uncompressed bcp-paired sides, under g_bcp_lk, for O(pairs) g_img_seen_buf checks
static void bcp_uncomp_set(int id_, const tex_t *t, int add) {   // caller holds g_bcp_lk
    for (uint32_t i = 0; i < g_nbcp_uncomp; i++) {
        if (g_bcp_uncomp[i].id == id_) {
            if (add) g_bcp_uncomp[i].t = *t;
            else g_bcp_uncomp[i] = g_bcp_uncomp[--g_nbcp_uncomp];
            return;
        }
    }
    if (!add) return;
    if (g_nbcp_uncomp == g_cap_bcp_uncomp) {
        g_cap_bcp_uncomp = g_cap_bcp_uncomp ? g_cap_bcp_uncomp * 2 : 16;
        g_bcp_uncomp = realloc_or_die(g_bcp_uncomp, (size_t)g_cap_bcp_uncomp * sizeof *g_bcp_uncomp, "uncompressed compressed-alias list");
    }
    g_bcp_uncomp[g_nbcp_uncomp++] = (bcp_ent){id_, *t};
}
static void bcp_idx(int id_, const tex_t *t, int add) {   // caller holds g_rmu (the registration's lock), and takes g_bcp_lk here
    int kt = bcp_kind(t);
    if (!kt) return;
    const bcp_side k = {t->mem, kt < 0}, ko = {t->mem, kt > 0};
    os_unfair_lock_lock(&g_bcp_lk);
    bcp_cell *c = nvn_hm_get(&g_bcp_idx, &k);
    uint32_t i = 0; if (c) { i = id_pos_get(&g_bcp_pos, id_, k.mem); if (i >= c->n || c->e[i].id != id_) i = c->n; }
    if (add) {
        if (!c || i == c->n) {
            if (!c || c->n == c->cap) {
                uint32_t cap = c ? c->cap * 2 : 2; bcp_cell *nc = realloc_or_die(c, sizeof *nc + cap * sizeof nc->e[0], "the compressed-alias index");
                if (!c) nc->n = 0;
                nc->cap = cap; c = nc; nvn_hm_put(&g_bcp_idx, &k, c);
            }
            i = c->n++;
        }
        c->e[i] = (bcp_ent){id_, *t};
        id_pos_set(&g_bcp_pos, id_, k.mem, i);
        const bcp_cell *o = nvn_hm_get(&g_bcp_idx, &ko);
        int paired = 0;
        for (uint32_t j = 0; o && j < o->n; j++) if (bcp_match(t, kt, &o->e[j].t, bcp_kind(&o->e[j].t))) {
            paired = 1;
            if (kt > 0) { bcp_uncomp_set(id_, t, 1); break; }
            bcp_uncomp_set(o->e[j].id, &o->e[j].t, 1);
        }
        if (paired) atomic_fetch_add_explicit(&g_bcp_pair_gen, 1, memory_order_release);
    } else if (c && i < c->n) {
        if (kt > 0) bcp_uncomp_set(id_, t, 0);
        id_pos_set(&g_bcp_pos, id_, NULL, 0);
        c->e[i] = c->e[--c->n];
        if (i < c->n) id_pos_set(&g_bcp_pos, c->e[i].id, k.mem, i);   // the last entry moved into the hole
        if (!c->n) { nvn_hm_del(&g_bcp_idx, &k); free(c); }
    }
    os_unfair_lock_unlock(&g_bcp_lk);
}
// The other side of t's pair as registered (*o): 1 when t has one. Takes g_bcp_lk only, so any thread may ask, holding g_rmu or not
static int bcp_find(const tex_t *t, tex_t *o) {
    if (!g_bcp_idx.n || !bcp_on()) return 0;
    int k = bcp_kind(t); if (!k) return 0;
    int got = 0; const bcp_side key = {t->mem, k > 0};   // the other side
    os_unfair_lock_lock(&g_bcp_lk);
    const bcp_cell *c = nvn_hm_get(&g_bcp_idx, &key);
    for (uint32_t i = 0; c && i < c->n && !got; i++) if (bcp_match(t, k, &c->e[i].t, bcp_kind(&c->e[i].t))) { *o = c->e[i].t; got = 1; }
    os_unfair_lock_unlock(&g_bcp_lk);
    return got;
}
// The host texture a side already has, made by nothing: its serial's, else the shared or packaged one of its storage and description; the base texture of a view
static id<MTLTexture> bcp_have(const tex_t *t) {
    id<MTLTexture> m = tex_made(t);
    if (!m && t->pool) { alias_key k = tex_alias_key(t); m = own_alias_peek(&k); }   // (sharing is by a pool's storage)
    if (!m && t->pool) { NvPkg *pk = pkg_shared(t); if (pk) m = pk->tex; }
    if (!m) return nil;
    while (m.parentTexture) m = m.parentTexture;
    return m;
}
// Whether two host textures were last made equal to each other (each holds the other's address, compared and never followed: a texture made again is another texture)
static char g_bcp_key;
static int bcp_synced(id<MTLTexture> a, id<MTLTexture> b) { NSValue *v = objc_getAssociatedObject(a, &g_bcp_key); return v && v.pointerValue == (__bridge void *)b; }
static void bcp_mark(id<MTLTexture> a, id<MTLTexture> b) {
    objc_setAssociatedObject(a, &g_bcp_key, [NSValue valueWithPointer:(__bridge void *)b], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    objc_setAssociatedObject(b, &g_bcp_key, [NSValue valueWithPointer:(__bridge void *)a], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}
static uint64_t g_bc_alias_n, g_bcp_copies, g_bcp_fills, g_bcp_ups;   // copies into an uncompressed side that went into the compressed texture; writes copied into the other side; sides filled before a write; upload-batch copies (bcp_up_blocks)
// Blocks [fx, fx + nx) x [fy, fy + ny) of level fl of `from` going to level tl of `to` at block (tx, ty), clipped to both levels. A block is a unit of the pair's bytes: a compressed
// texture's 4x4 pixels and the other texture's one texel of the same size; of two uncompressed textures, a texel of the wider format and as many of the narrower one side by side.
// 0 when the two cannot be copied (formats, levels); 1 with *g filled, g->img 0 when the region lies outside a level
enum { BCP_WHOLE = 1 << 30 };   // a region's block count meaning "to the level's edge"
typedef struct { MTLOrigin fo, too; MTLSize fs, ts; NSUInteger row, img; } bcp_geo;
static int bcp_geom(id<MTLTexture> from, unsigned fl, NSUInteger fx, NSUInteger fy, NSUInteger nx, NSUInteger ny, id<MTLTexture> to, unsigned tl, NSUInteger tx, NSUInteger ty, bcp_geo *g) {
    int fc = mtl_fmt_block(from.pixelFormat), tc = mtl_fmt_block(to.pixelFormat);
    size_t fb = fc ? (size_t)bc_block_bytes(from.pixelFormat) : mtl_pf_bytes(from.pixelFormat), tb = tc ? (size_t)bc_block_bytes(to.pixelFormat) : mtl_pf_bytes(to.pixelFormat), ub = MAX(fb, tb);
    if ((fc && tc) || !fb || !tb || ub % fb || ub % tb || ((fc || tc) && (fb != tb || (ub != 8 && ub != 16))) || mtl_fmt_depth(from.pixelFormat) || mtl_fmt_depth(to.pixelFormat)
        || fl >= from.mipmapLevelCount || tl >= to.mipmapLevelCount) return 0;
    *g = (bcp_geo){0};
    NSUInteger fux = fc ? 4 : ub / fb, fuy = fc ? 4 : 1, tux = tc ? 4 : ub / tb, tuy = tc ? 4 : 1;   // a block's texels on each side
    NSUInteger fw = MAX(from.width >> fl, (NSUInteger)1), fh = MAX(from.height >> fl, (NSUInteger)1), tw = MAX(to.width >> tl, (NSUInteger)1), th = MAX(to.height >> tl, (NSUInteger)1);
    if (!fc && !tc && ((fw % fux) || (tw % tux) || fw * fb != tw * tb)) return 0;
    NSUInteger fbw = (fw + fux - 1) / fux, fbh = (fh + fuy - 1) / fuy, tbw = (tw + tux - 1) / tux, tbh = (th + tuy - 1) / tuy;   // the levels in blocks
    if (fx >= fbw || fy >= fbh || tx >= tbw || ty >= tbh) return 1;
    nx = MIN(nx, MIN(fbw - fx, tbw - tx)); ny = MIN(ny, MIN(fbh - fy, tbh - ty));
    if (!nx || !ny) return 1;
    g->row = nx * ub; g->img = g->row * ny;
    g->fo = MTLOriginMake(fx * fux, fy * fuy, 0); g->too = MTLOriginMake(tx * tux, ty * tuy, 0);
    g->fs = MTLSizeMake(MIN(nx * fux, fw - fx * fux), MIN(ny * fuy, fh - fy * fuy), 1);   // a compressed region may end in a partial block only at the level's edge
    g->ts = MTLSizeMake(MIN(nx * tux, tw - tx * tux), MIN(ny * tuy, th - ty * tuy), 1);
    return 1;
}
// The copy in the replay's own command order: in the copy encoder behind its barrier (blit), through a private staging buffer every copy reuses (blit orders each after the one before),
// with the forms without options: deferred encoding (DM_NVN_ENC_THREAD, on by default on iOS) records only those (nvn_rec.h RO_C_COPY_TB / RO_C_COPY_BT); with options it stopped the
// host. Batches multi-slice array copies into a single staging pass (<= 16 MiB, 2 barriers total instead of 2*ns) and optionally returns the staging buffer in *out_st so bcp_after_to
// can feed gsb_store_buf directly without re-copying `to` back into g_gsb_st. 0 when the two cannot be copied (bcp_geom, no staging buffer), else 1, also when the region lies outside a level
static int bcp_blocks_batch(id<MTLTexture> from, unsigned fl, unsigned fz0, NSUInteger fx, NSUInteger fy, NSUInteger nx, NSUInteger ny,
                            id<MTLTexture> to, unsigned tl, unsigned tz0, NSUInteger tx, NSUInteger ty, unsigned ns,
                            bcp_geo *out_g, id<MTLBuffer> *out_st) {
    if (out_st) *out_st = nil;
    bcp_geo g; if (!bcp_geom(from, fl, fx, fy, nx, ny, to, tl, tx, ty, &g)) return 0;
    if (out_g) *out_g = g;
    if (!g.img || !ns) return 1;
    enum { BCP_BATCH_CAP = 16u << 20 };
    if (ns == 1 || (uint64_t)g.img * ns <= BCP_BATCH_CAP) {
        size_t total = (size_t)g.img * ns;
        static id<MTLBuffer> st;   // kept resident from copy to copy, replaced (deferred) by a larger one
        if (!st || st.length < total) {
            if (st) defer_obj_release(st);
            st = [g_dev newBufferWithLength:total options:MTLResourceStorageModePrivate];
            if (!st) { RED_ONCE(156, "compressed alias copy: no %#lx-byte staging buffer", (unsigned long)total); return 0; }
            res_add(st);
        }
        id<MTL4ComputeCommandEncoder> e = blit();
        for (unsigned i = 0; i < ns; i++)
            enc_b_copy_texture_buffer(e, from, fz0 + i, fl, g.fo, g.fs, st, (size_t)i * g.img, g.row, g.img);
        blit_barrier();
        for (unsigned i = 0; i < ns; i++)
            enc_b_copy_buffer_texture(e, st, (size_t)i * g.img, g.row, g.img, g.ts, to, tz0 + i, tl, g.too);
        if (out_st) *out_st = st;
        return 1;
    }
    for (unsigned i = 0; i < ns; i++)
        if (!bcp_blocks_batch(from, fl, fz0 + i, fx, fy, nx, ny, to, tl, tz0 + i, tx, ty, 1, NULL, NULL)) return 0;
    return 1;
}
static int bcp_blocks(id<MTLTexture> from, unsigned fl, unsigned fz, NSUInteger fx, NSUInteger fy, NSUInteger nx, NSUInteger ny, id<MTLTexture> to, unsigned tl, unsigned tz, NSUInteger tx, NSUInteger ty) {
    return bcp_blocks_batch(from, fl, fz, fx, fy, nx, ny, to, tl, tz, tx, ty, 1, NULL, NULL);
}
// The backing textures are 2D or 2D arrays, including all six faces of a cubemap.
static NSUInteger bcp_slices(id<MTLTexture> a, id<MTLTexture> b) { return MIN(a.arrayLength, b.arrayLength); }
// Every shared subresource of `from` into `to` in the upload batch, which the GPU runs before the replay's segment that follows (as a texture's fill from its storage, tex_init_fill):
// a side made where no copy may be encoded in the replay's order (a texture binding resolved inside a render pass), and a side the CPU's bytes were uploaded into. Submit thread only
static int bcp_up_blocks(id<MTLTexture> from, id<MTLTexture> to) {
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) return 0;   // the upload batch belongs to the submit thread
    NSUInteger levels = MIN(from.mipmapLevelCount, to.mipmapLevelCount), slices = bcp_slices(from, to);
    for (unsigned l = 0; l < levels; l++) {
        bcp_geo g; if (!bcp_geom(from, l, 0, 0, BCP_WHOLE, BCP_WHOLE, to, l, 0, 0, &g) || !g.img) return 0;
        if (slices) tex_wf_note_tex(to);
        for (unsigned s = 0; s < slices; s++) {
            up_begin(); size_t off = 0; id<MTLBuffer> sb = up_alloc(g.img, &off); up_begin();
            up_t2b_add(from, s, l, g.fo, g.fs, sb, off, g.row, g.img);
            up_blit_add_at(sb, off, g.row, g.img, g.ts, to, s, l, g.too); g_up_blits[g_nup_blits - 1].bar = 1;
            [g_up_texs addObject:to];
        }
    }
    if (!g_cb) up_flush();
    g_bcp_ups++;
    return 1;
}
// Before a GPU write of side t into its host texture m: m is filled from the other side's texture when they are not equal yet. 1 when t has a pair (*o its other side)
static int bcp_before(const tex_t *t, id<MTLTexture> mt, tex_t *o) {
    if (!mt || !bcp_find(t, o)) return 0;
    if (g_nbcp && bcp_pend_hits_other(t)) {
        if (g_enc) rp_end();
        else bcp_flush();
    }
    id<MTLTexture> m = mt; while (m.parentTexture) m = m.parentTexture;
    id<MTLTexture> om = bcp_have(o);
    if (om && om != m && !bcp_synced(m, om)) {
        NSUInteger levels = MIN(m.mipmapLevelCount, om.mipmapLevelCount), slices = bcp_slices(m, om);
        for (unsigned l = 0; l < levels; l++)
            if (!bcp_blocks_batch(om, l, 0, 0, 0, BCP_WHOLE, BCP_WHOLE, m, l, 0, 0, 0, (unsigned)slices, NULL, NULL)) return 1;
        bcp_mark(m, om);
        if (!g_bcp_fills++) MLOG("compressed alias: ser=%llu (%ux%u format %#x) filled from ser=%llu (%ux%u format %#x) before its first write", (unsigned long long)t->serial, t->d.width, t->d.height,
                                 t->d.format, (unsigned long long)o->serial, o->d.width, o->d.height, o->d.format);
        PD("t compressed alias fill: ser=%llu from ser=%llu", (unsigned long long)t->serial, (unsigned long long)o->serial);
    }
    return 1;
}
// After a GPU write of side t: the written blocks of its level `level` go into the other side's level of the same number. r: the written region in t's own texels (blocks of an
// uncompressed side, pixels of a compressed one), starting at face `first`; NULL for the whole level across all faces
static void bcp_after_to(const tex_t *t, const tex_t *op, unsigned level, unsigned first, const NVNcopyRegion *r) {
    tex_t o = *op;
    id<MTLTexture> m = bcp_have(t); if (!m) return;
    int to_bc = bcp_kind(&o) < 0;
    id<MTLTexture> om = to_bc ? tex_mtl_replay(&o) : bcp_have(&o);   // the compressed side is made (shaders sample it); an uncompressed one follows only a texture it has
    while (om.parentTexture) om = om.parentTexture;
    if (!om || om == m) return;
    NSUInteger bx = 0, by = 0, nx = BCP_WHOLE, ny = BCP_WHOLE, end = bcp_slices(m, om);
    if (r) {
        if (r->xoffset < 0 || r->yoffset < 0 || r->width <= 0 || r->height <= 0 || r->depth < 0) return;
        if (to_bc) { bx = (NSUInteger)r->xoffset; by = (NSUInteger)r->yoffset; nx = (NSUInteger)r->width; ny = (NSUInteger)r->height; }
        else { bx = (NSUInteger)r->xoffset / 4; by = (NSUInteger)r->yoffset / 4; nx = ((NSUInteger)r->xoffset + r->width + 3) / 4 - bx; ny = ((NSUInteger)r->yoffset + r->height + 3) / 4 - by; }
        end = MIN(end, (NSUInteger)first + MAX(r->depth, 1));
    }
    if (first >= end) return;
    unsigned ns = (unsigned)(end - first);
    bcp_geo g; id<MTLBuffer> st = nil;
    if (!bcp_blocks_batch(m, level, first, bx, by, nx, ny, om, level, first, bx, by, ns, &g, &st) || !g.img) return;
    if (!r && m.mipmapLevelCount == 1 && om.mipmapLevelCount == 1) bcp_mark(m, om);
    // Into storage the CPU can read, as every GPU write the host stores there (gsb_store): a write through the other side that is not stored itself (an image store) reaches the
    // storage this way, and a compressed side taken from its storage, re-uploaded when the CPU writes nearby, keeps it (gsb_held, mtl_tex_cpu_rewritten). When all slices fit in
    // the staging buffer with 16-byte-aligned start and no RB swap, feed gsb_store_buf directly from st to avoid re-copying om back into g_gsb_st.
    NVNcopyRegion rr = {(int)g.too.x, (int)g.too.y, 0, (int)g.ts.width, (int)g.ts.height, (int)ns};
    if (st && gsb_target(&o) && gsb_host_ok(&o, om) && !rb_copy_shift(&o, om) && g.too.x == 0 && g.too.y == 0)
        gsb_store_buf(&o, level, first, ns, &rr, st.gpuAddress, g.row, g.img);
    else
        gsb_store(&o, om, level, first, ns, &rr);
    if (!g_bcp_copies++) MLOG("compressed alias: a GPU write of ser=%llu (%ux%u format %#x) goes into ser=%llu (%ux%u format %#x), level %u%s", (unsigned long long)t->serial, t->d.width, t->d.height,
                              t->d.format, (unsigned long long)o.serial, o.d.width, o.d.height, o.d.format, level, r ? "" : ", whole");
    PD("t compressed alias: ser=%llu → ser=%llu level %u blocks %lu,%lu size %lux%lu", (unsigned long long)t->serial, (unsigned long long)o.serial, level, (unsigned long)bx, (unsigned long)by,
       (unsigned long)MIN(nx, (NSUInteger)99999), (unsigned long)MIN(ny, (NSUInteger)99999));
}
static void bcp_after(const tex_t *t, unsigned level, unsigned first, const NVNcopyRegion *r) { tex_t o; if (bcp_find(t, &o)) bcp_after_to(t, &o, level, first, r); }
// A side's host texture just made as a GPU texture (tex_mtl_, before its fill from storage or zeros): filled from the other side's texture when that one has one, as the storage
// holds those bytes on the console. A side made where no copy may run in the replay's order (a texture binding resolved for a draw inside a render pass) and read before its first
// write saw what it was made with. The fill runs in the upload batch, so it takes the other side as the segments before this one left it; a write of the other side earlier in
// the same segment is not in it. Not marked equal for that reason: the side's first write fills it again in the replay's order (bcp_before)
static int bcp_up_fill(const tex_t *t, id<MTLTexture> mt) {
    tex_t o; if (!mt || !bcp_find(t, &o)) return 0;
    id<MTLTexture> om = bcp_have(&o), m = mt; while (m.parentTexture) m = m.parentTexture;
    if (!om || om == m || !bcp_up_blocks(om, m)) return 0;
    static int nl; if (nl++ < 4) MLOG("compressed alias: ser=%llu (%ux%u format %#x) made after ser=%llu (%ux%u format %#x): filled from it in the upload batch", (unsigned long long)t->serial,
                                    t->d.width, t->d.height, t->d.format, (unsigned long long)o.serial, o.d.width, o.d.height, o.d.format);
    return 1;
}
// A side the CPU's bytes were uploaded into from its storage (a packaged texture, at its first use or after the CPU wrote its pages): the other side's texture, when it has one,
// takes them too, in the same upload batch. On the console the CPU's write is a write of both; an uncompressed side the shaders write is a GPU texture, never taken from its
// storage (tex_storage_ok), and kept its old bytes
static void bcp_up_follow(const tex_t *t, id<MTLTexture> mt) {
    tex_t o; if (!mt || !bcp_find(t, &o)) return;
    id<MTLTexture> om = bcp_have(&o), m = mt; while (m.parentTexture) m = m.parentTexture;
    if (!om || om == m || !bcp_up_blocks(m, om)) return;
    static int nl; if (nl++ < 4) MLOG("compressed alias: the CPU's bytes uploaded into ser=%llu (%ux%u format %#x) go into ser=%llu (%ux%u format %#x) in the upload batch", (unsigned long long)t->serial,
                                    t->d.width, t->d.height, t->d.format, (unsigned long long)o.serial, o.d.width, o.d.height, o.d.format);
}
// Writes that land later in command order: image stores of a dispatch or a draw, render targets. Each side is filled before (bcp_before), and copied into the other side when the
// pass ends (rp_end_at) or, across consecutive compute dispatches writing the same atlas, lazily before any reader/other-side writer/pass/copy/commit observes it (bcp_flush), coalescing
// repeated tile dispatches (e.g. virtual-texture BC transcoding) into one whole-level copy + gsb_store instead of N.
// Writes belonging to an upcoming draw or dispatch (image_prepare before rp_begin_ex / enc_c_dispatch) are staged in g_bcp_stage within a scoped frame and promoted into g_bcp_pend
// only once the draw or dispatch actually commits, so pre-pass flushes (rp_begin_ex_, pass splits, cs_hoist_try, clear-only pre-passes) only flush already-completed / open-pass writes
// and skipped draws never pollute g_bcp_pend.
enum { BCP_PEND = 16 };
typedef struct { tex_t written, other; uint32_t levels; uint64_t bar, sub; uint8_t gsb; } bcp_pend_ent;
static bcp_pend_ent g_bcp_pend[BCP_PEND];   // pair found when noted: the flush runs in rp_end_at and may hold g_rmu
static bcp_pend_ent g_bcp_stage[BCP_PEND];
static int g_nbcp_stage, g_bcp_stage_depth, g_bcp_stage_base;
static bcp_stage_frame bcp_stage_push(void) {
    bcp_stage_frame f = {g_nbcp_stage, g_bcp_stage_base};
    g_bcp_stage_base = g_nbcp_stage;
    g_bcp_stage_depth++;
    return f;
}
static void bcp_pend_add(const tex_t *t, const tex_t *o, uint32_t levels, uint8_t gsb) {
    for (int i = 0; i < g_nbcp; i++)
        if (g_bcp_pend[i].written.serial == t->serial && g_bcp_pend[i].written.mem == t->mem) {
            g_bcp_pend[i].levels |= levels;
            g_bcp_pend[i].bar = g_fb_bar;
            g_bcp_pend[i].sub = g_sub_serial;
            g_bcp_pend[i].gsb |= gsb;
            return;
        }
    if (g_nbcp == BCP_PEND) {
        if (!g_enc) bcp_flush();
        else { RED_ONCE(202, "compressed alias: more than %d sides written in one pass; ser=%llu is not copied into its other side", BCP_PEND, (unsigned long long)t->serial); return; }
    }
    g_bcp_pend[g_nbcp++] = (bcp_pend_ent){*t, *o, levels, g_fb_bar, g_sub_serial, gsb};
}
static void bcp_stage_commit(void) {
    if (g_bcp_stage_depth <= 0 || g_nbcp_stage <= g_bcp_stage_base) return;
    int base = g_bcp_stage_base, cnt = g_nbcp_stage - base;
    bcp_pend_ent tmp[BCP_PEND];
    memcpy(tmp, g_bcp_stage + base, (size_t)cnt * sizeof tmp[0]);
    g_nbcp_stage = base;
    for (int i = 0; i < cnt; i++) bcp_pend_add(&tmp[i].written, &tmp[i].other, tmp[i].levels, tmp[i].gsb);
}
static void bcp_stage_commit_keep(void) {
    if (g_bcp_stage_depth <= 0 || g_nbcp_stage <= g_bcp_stage_base) return;
    int cnt = g_nbcp_stage - g_bcp_stage_base;
    bcp_pend_ent tmp[BCP_PEND];
    memcpy(tmp, g_bcp_stage + g_bcp_stage_base, (size_t)cnt * sizeof tmp[0]);
    for (int i = 0; i < cnt; i++) bcp_pend_add(&tmp[i].written, &tmp[i].other, tmp[i].levels, tmp[i].gsb);
}
static void bcp_stage_pop(bcp_stage_frame f) {
    g_nbcp_stage = f.base;
    g_bcp_stage_base = f.prev_base;
    g_bcp_stage_depth--;
}
static int bcp_pend_hits_other(const tex_t *t) {
    if (!g_nbcp || !t || !t->mem) return 0;
    for (int i = 0; i < g_nbcp; i++)
        if (t->serial != g_bcp_pend[i].written.serial && tex_storage_overlap_direct(t, &g_bcp_pend[i].other)) return 1;
    return 0;
}
static int bcp_pend_hits_tex(const tex_t *t) {
    if (!g_nbcp || !t || !t->mem) return 0;
    for (int i = 0; i < g_nbcp; i++)
        if (t->serial == g_bcp_pend[i].written.serial || t->serial == g_bcp_pend[i].other.serial || tex_storage_overlap_direct(t, &g_bcp_pend[i].other)) return 1;
    return 0;
}
static int bcp_pend_hits_range(uint64_t lo, uint64_t hi) {
    if (!g_nbcp || hi <= lo) return 0;
    for (int i = 0; i < g_nbcp; i++) {
        uint64_t olo = (uint64_t)(uintptr_t)g_bcp_pend[i].other.mem;
        uint64_t osz = g_bcp_pend[i].other.L.size ? g_bcp_pend[i].other.L.size : 1ull;
        uint64_t ohi = osz > UINT64_MAX - olo ? UINT64_MAX : olo + osz;
        if (lo < ohi && olo < hi) return 1;
    }
    return 0;
}
static int bcp_pend_any_gsb(void) { for (int i = 0; i < g_nbcp; i++) if (g_bcp_pend[i].gsb) return 1; return 0; }
static int bcp_pend_any_bar(void) { for (int i = 0; i < g_nbcp; i++) if (g_bcp_pend[i].bar != g_fb_bar || g_bcp_pend[i].sub != g_sub_serial) return 1; return 0; }
static void bcp_wrote_pass(const tex_t *t, id<MTLTexture> m, unsigned level) {
    if (!g_bcp_idx.n || level >= 32 || !bcp_kind(t)) return;
    tex_t o; if (!bcp_before(t, m, &o)) return;
    bcp_pend_add(t, &o, 1u << level, (uint8_t)(gsb_target(&o) != 0));
}
static void bcp_wrote(const tex_t *t, id<MTLTexture> m, unsigned level) {
    if (!g_bcp_idx.n || level >= 32 || !bcp_kind(t)) return;
    tex_t o; if (!bcp_before(t, m, &o)) return;
    uint32_t bit = 1u << level;
    uint8_t gsb = (uint8_t)(gsb_target(&o) != 0);
    if (g_bcp_stage_depth <= 0) { bcp_pend_add(t, &o, bit, gsb); return; }
    for (int i = g_bcp_stage_base; i < g_nbcp_stage; i++)
        if (g_bcp_stage[i].written.serial == t->serial && g_bcp_stage[i].written.mem == t->mem) { g_bcp_stage[i].levels |= bit; return; }
    if (g_nbcp_stage == BCP_PEND) {
        RED_ONCE(202, "compressed alias: more than %d sides written in one pass; ser=%llu is not copied into its other side", BCP_PEND, (unsigned long long)t->serial);
        return;
    }
    g_bcp_stage[g_nbcp_stage++] = (bcp_pend_ent){*t, o, bit, g_fb_bar, g_sub_serial, gsb};
}
static void bcp_flush(void) {
    int n = g_nbcp; g_nbcp = 0;
    for (int i = 0; i < n; i++) for (uint32_t levels = g_bcp_pend[i].levels; levels; levels &= levels - 1)
        bcp_after_to(&g_bcp_pend[i].written, &g_bcp_pend[i].other, (unsigned)__builtin_ctz(levels), 0, NULL);
}
static void bcp_flush_idle(void) { if (g_nbcp && !g_enc) bcp_flush(); }
// Propagate GPU writes to uncompressed compressed-alias textures observed via g_img_seen_buf (dm_pool_mark on writable
// non-buffer bindless image pools). Only runs outside a render pass and without g_rmu; O(registered paired uncompressed sides).
static void bcp_img_seen_scan(void) {
    if (!g_enc && g_nbcp) bcp_flush();
    if (!g_img_seen_buf || !g_bcp_idx.n || g_enc || !g_cb || !bcp_on()) return;
    _Atomic uint32_t *w = (_Atomic uint32_t *)g_img_seen_buf.contents;
    tex_t hits[16]; int nh = 0;
    os_unfair_lock_lock(&g_bcp_lk);
    for (uint32_t i = 0; i < g_nbcp_uncomp && nh < 16; i++) {
        int id_ = g_bcp_uncomp[i].id;
        if (id_ < 0 || (uint32_t)id_ >= POOL_SEEN_WORDS * 32u) continue;
        uint32_t bit = 1u << ((uint32_t)id_ & 31u);
        uint32_t word = atomic_load_explicit(w + ((uint32_t)id_ >> 5), memory_order_relaxed);
        if (!(word & bit)) continue;
        atomic_fetch_and_explicit(w + ((uint32_t)id_ >> 5), ~bit, memory_order_relaxed);
        hits[nh++] = g_bcp_uncomp[i].t;
    }
    os_unfair_lock_unlock(&g_bcp_lk);
    for (int i = 0; i < nh; i++) {
        tex_t o;
        if (!bcp_find(&hits[i], &o)) continue;
        unsigned nl = MAX(hits[i].d.levels, 1u);
        for (unsigned lv = 0; lv < nl; lv++) bcp_after_to(&hits[i], &o, lv, 0, NULL);
    }
}
// A plain copy into an uncompressed side that either has no texture of its own (Monster Jam's caches) or lacks the destination mip level (an uncompressed block view declares the
// compressed texture's levels, more than Metal allows for its smaller size: TIEBREAK's 64x32x2 RGBA32UI declares the 9 levels of a 256x128 BC texture while Metal gives it 7,
// GitHub issue #3593). The blocks go straight into the compressed side's level, layer by layer, and into storage the CPU can read (gsb_store), without making an alias texture or
// losing tail levels to tex_level_ok. Runs before copy_t2t makes the destination's texture. Returns 1 when it took the copy
static uint64_t g_bc_alias_tail_n;
static int bc_alias_copy(const p_copy_t2t *c, id<MTLTexture> s, unsigned sl, unsigned sz0, unsigned dl, unsigned dz0) {
    const tex_t *dt = c->dst; tex_t o;
    if (!dt || !c->src || c->src->d.target == 2 || (c->flags & ~NVN_COPY_FLAGS_ENGINE_2D_BIT) || mtl_fmt_block(s.pixelFormat) || s.sampleCount != 1) return 0;
    int nz = c->sr.depth ? c->sr.depth : 1;
    if (c->sr.width != c->dr.width || c->sr.height != c->dr.height || nz <= 0 || nz != (c->dr.depth ? c->dr.depth : 1) || c->sr.width <= 0 || c->sr.height <= 0
        || c->sr.xoffset < 0 || c->sr.yoffset < 0 || c->sr.zoffset < 0 || c->dr.xoffset < 0 || c->dr.yoffset < 0 || c->dr.zoffset < 0) return 0;
    if (!g_bcp_idx.n || bcp_kind(dt) <= 0 || dl >= MAX(dt->d.levels, 1u) || !bcp_find(dt, &o)) return 0;
    id<MTLTexture> have = bcp_have(dt);
    if (have && dl < have.mipmapLevelCount) return 0;   // an already-backed alias that holds dl takes the copy, and its pair follows (bcp_after)
    id<MTLTexture> bc = tex_mtl_replay(&o); while (bc.parentTexture) bc = bc.parentTexture;
    bcp_geo g;
    if (!bc || dl >= bc.mipmapLevelCount
        || (NSUInteger)sz0 + (NSUInteger)c->sr.zoffset + (NSUInteger)nz > s.arrayLength
        || (NSUInteger)dz0 + (NSUInteger)c->dr.zoffset + (NSUInteger)nz > bc.arrayLength
        || !bcp_geom(s, sl, (NSUInteger)c->sr.xoffset, (NSUInteger)c->sr.yoffset, (NSUInteger)c->sr.width, (NSUInteger)c->sr.height, bc, dl, (NSUInteger)c->dr.xoffset, (NSUInteger)c->dr.yoffset, &g)) return 0;
    for (int z = 0; z < nz; z++)
        if (!bcp_blocks(s, sl, sz0 + (unsigned)c->sr.zoffset + (unsigned)z, (NSUInteger)c->sr.xoffset, (NSUInteger)c->sr.yoffset, (NSUInteger)c->sr.width, (NSUInteger)c->sr.height,
                        bc, dl, dz0 + (unsigned)c->dr.zoffset + (unsigned)z, (NSUInteger)c->dr.xoffset, (NSUInteger)c->dr.yoffset)) return z > 0;
    sparse_gpu_wrote(&o); tu_wrote(bc);
    if (g.img) gsb_store(&o, bc, dl, dz0 + (unsigned)c->dr.zoffset, (unsigned)nz, &(NVNcopyRegion){(int)g.too.x, (int)g.too.y, 0, (int)g.ts.width, (int)g.ts.height, nz});   // into storage the CPU can read, as copy_t2t stores its destination
    if (have && !g_bc_alias_tail_n++) MLOG("texture copy into level %u of a texture aliasing a compressed one, beyond the %lu levels its size holds: %dx%d texels (serial %llu) go into blocks %d,%d of compressed serial %llu's level %u",
                                           dl, (unsigned long)have.mipmapLevelCount, c->sr.width, c->sr.height, (unsigned long long)dt->serial, c->dr.xoffset, c->dr.yoffset, (unsigned long long)o.serial, dl);
    if (!g_bc_alias_n++) MLOG("texture copy into a texture aliasing a compressed one: %dx%d texels of Metal format %lu (serial %llu) go into blocks %d,%d of compressed serial %llu (format %lu, level %u)",
                              c->sr.width, c->sr.height, (unsigned long)s.pixelFormat, (unsigned long long)dt->serial, c->dr.xoffset, c->dr.yoffset, (unsigned long long)o.serial, (unsigned long)bc.pixelFormat, dl);
    PD("t compressed alias: dst=%llu lv%u → ser=%llu at blocks %d,%d size %dx%dx%d", dt->serial, dl, o.serial, c->dr.xoffset, c->dr.yoffset, c->sr.width, c->sr.height, nz);
    return 1;
}
// ---------- Demand-driven uncompressed storage aliases: copy-on-read across uncompressed 2D formats at shared guest storage ----------
// On the Switch, two 2D single-sample block-linear uncompressed colour textures at the same storage address whose row byte widths (width * bytes/texel) and heights match share the
// exact same Tegra GOB rows: Ocarina of Time 1.0.0's NDSR upscaler stores through an R8 image four times as wide as the RGBA8 texture its next pass reads, then stores through an
// R32UI image that the final pass reads as RGB9E5 at storage the scene also uses as R11G11B10F. Metal forbids format views across different texel sizes, and eagerly copying on every
// write wastes whole-level copies on reused transient targets (e.g. 1.1.1's 1080p R11G11B10F scene target sharing storage with RGB9E5/R32UI). Instead, we record the latest writer
// per storage address in O(1) at write time (zero GPU copies), and copy level 0 through bcp_blocks lazily only when a different compatible format at that storage is actually read
// (or partially written, or read-write / atomic-imaged, or write-only imaged after a whole-level clear). Compressed-alias pairs (bcp_*) stay separate so compressed-partner selection
// is never shadowed by uncompressed aliases. DM_NVN_BC_ALIAS=0 disables both for A/B tests.
@interface NvUaStamp : NSObject { @public const void *mem; uint64_t gen; } @end
@implementation NvUaStamp @end
static char g_ua_stamp_key;
typedef struct {
    const void *mem, *pool;
    tex_t t;
    void *root;          // writer's root MTLTexture address at write time (identity compare only, never dereferenced)
    int bpp;             // bytes per texel: 1, 2, 4, 8 or 16
    uint64_t gen;
    uint64_t bar, sub;   // g_fb_bar and g_sub_serial at write time (~0ull bar for CPU uploads, visible immediately)
    uint8_t is_clear, zero_clear, bdirty, bsynced;
} ua_entry;
typedef struct { int id; int bpp; nvn_texdesc d; } ua_reg_ent;
typedef struct { uint32_t n, cap; ua_reg_ent e[]; } ua_reg_cell;
static nvn_hmap g_ua_reg = {.klen = sizeof(const void *)};   // under leaf lock g_ua_reg_lk (never taken before g_rmu): t->mem → live registered uncompressed 2D textures
static os_unfair_lock g_ua_reg_lk = OS_UNFAIR_LOCK_INIT;
static _Atomic uint64_t g_ua_reg_gen;                        // bumped when g_ua_reg changes
static id_pos_tab g_ua_pos;                                  // under g_ua_reg_lk: each ID's place in g_ua_reg (id_pos)
// Registration changes since the replay thread last looked (under g_ua_reg_lk): ua_hot_refresh brings g_ua_hot up to date from these alone. A game that registers textures
// over written storage all the time (Mario Kart World: about 46 changes a frame, 1,800 writer entries) otherwise pays a walk of every writer entry for each draw that follows a change.
enum { UA_REG_EV = 2048 };
typedef struct { const void *mem; int id; } ua_reg_ev;
static ua_reg_ev g_ua_reg_ev[UA_REG_EV];
static uint32_t g_nua_reg_ev;
static int g_ua_reg_ev_over;                                 // more changes than the list holds: the next refresh walks every writer entry
enum { UA_RSN_DIRECT = 0, UA_RSN_CLEAR = 1, UA_RSN_BINDLESS = 2, UA_RSN_N = 3 };
static nvn_hmap g_ua_wr = {.klen = sizeof(const void *)};   // replay-thread-only: t->mem → malloc'd ua_entry
static _Atomic uint64_t g_ua_bits[64];                      // 4096-bit bloom filter of keys in g_ua_wr (set on replay thread, tested by ua_reg_idx to avoid spurious refreshes)
static uint64_t *g_ua_hot;                                  // bitmap of the registered tids whose storage a compatible texture of another format wrote last (replay-thread-only);
static uint32_t g_ua_hot_words;                             // it grows to the highest such ID: Mario Kart World's IDs pass 65,536, and a fixed bitmap had to call every ID above it hot
static uint32_t g_ua_hot_n;
static uint64_t g_ua_reg_seen;
static uint64_t g_ua_gen;
static const void **g_ua_bdirty; static uint32_t g_nua_bdirty, g_cua_bdirty;
static os_unfair_lock g_ua_drop_lk = OS_UNFAIR_LOCK_INIT;
static const void **g_ua_drops; static uint32_t g_nua_drops, g_cua_drops;
static _Atomic uint32_t g_ua_drop_n;
static inline uint32_t ua_bit_idx(const void *mem) { return (uint32_t)((((uintptr_t)mem >> 8) * 11400714819323198485ull) >> 52); }
static inline int ua_bit_test(const void *mem) { uint32_t h = ua_bit_idx(mem); return (int)((atomic_load_explicit(&g_ua_bits[h >> 6], memory_order_relaxed) >> (h & 63)) & 1); }
static inline void ua_bit_set(const void *mem) { uint32_t h = ua_bit_idx(mem); atomic_fetch_or_explicit(&g_ua_bits[h >> 6], 1ull << (h & 63), memory_order_relaxed); }
static inline int ua_hot_test(int tid) {
    return tid >= 0 && ((unsigned)tid >> 6) < g_ua_hot_words && ((g_ua_hot[(unsigned)tid >> 6] >> (tid & 63)) & 1);
}
static inline void ua_hot_mark(int tid) {
    if (tid < 0) return;
    uint32_t w = (unsigned)tid >> 6;
    if (w >= g_ua_hot_words) {
        uint32_t nw = MAX(g_ua_hot_words * 2, MAX(w + 1, 1024u));
        g_ua_hot = realloc_or_die(g_ua_hot, nw * sizeof *g_ua_hot, "uncompressed alias hot IDs");
        memset(g_ua_hot + g_ua_hot_words, 0, (nw - g_ua_hot_words) * sizeof *g_ua_hot);
        g_ua_hot_words = nw;
    }
    uint64_t m = 1ull << (tid & 63);
    if (!(g_ua_hot[w] & m)) { g_ua_hot[w] |= m; g_ua_hot_n++; }
}
static inline void ua_hot_clear(int tid) {
    if (tid < 0 || ((unsigned)tid >> 6) >= g_ua_hot_words) return;
    uint64_t m = 1ull << (tid & 63);
    if (g_ua_hot[(unsigned)tid >> 6] & m) { g_ua_hot[(unsigned)tid >> 6] &= ~m; g_ua_hot_n--; }
}
static int ua_kind_desc(const nvn_texdesc *d) {
    if (!d || d->target != NVN_TEXTURE_TARGET_2D || d->samples > 1 || (d->flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) || fmt_depth(d->format)) return 0;
    int bw = 0, bh = 0, b = nvn_fmt_bpb(d->format, &bw, &bh);
    return bw == 1 && bh == 1 && b && !(b & (b - 1)) && b <= 16 ? b : 0;
}
static int ua_kind(const tex_t *t) { return t && t->mem ? ua_kind_desc(&t->d) : 0; }
static void ua_reg_changed_locked(const void *mem, int id_) {   // caller holds g_ua_reg_lk: a registration at written storage came or went
    if (g_nua_reg_ev == UA_REG_EV) g_ua_reg_ev_over = 1;
    else g_ua_reg_ev[g_nua_reg_ev++] = (ua_reg_ev){mem, id_};
    atomic_fetch_add_explicit(&g_ua_reg_gen, 1, memory_order_release);
}
static uint32_t ua_reg_find(const ua_reg_cell *c, const void *mem, int id_) {   // caller holds g_ua_reg_lk: id_'s index in c (the cell at mem), or c->n when it is not there
    if (!c) return 0;
    uint32_t i = id_pos_get(&g_ua_pos, id_, mem);
    return i < c->n && c->e[i].id == id_ ? i : c->n;
}
static void ua_reg_idx(int id_, const tex_t *t, int add) {   // caller holds g_rmu; takes leaf lock g_ua_reg_lk
    int bpp = ua_kind(t); if (!bpp) return;
    const void *k = t->mem;
    os_unfair_lock_lock(&g_ua_reg_lk);
    ua_reg_cell *c = nvn_hm_get(&g_ua_reg, &k);
    uint32_t i = ua_reg_find(c, k, id_);
    if (add) {
        int unchanged = 0;
        if (!c || i == c->n) {
            if (!c || c->n == c->cap) {
                uint32_t cap = c ? c->cap * 2 : 2;
                ua_reg_cell *nc = realloc_or_die(c, sizeof *nc + cap * sizeof nc->e[0], "uncompressed alias registration index");
                if (!c) nc->n = 0;
                nc->cap = cap; c = nc; nvn_hm_put(&g_ua_reg, &k, c);
            }
            i = c->n++;
        } else {
            unchanged = c->e[i].bpp == bpp && memcmp(&c->e[i].d, &t->d, sizeof t->d) == 0;
        }
        c->e[i] = (ua_reg_ent){.id = id_, .bpp = bpp, .d = t->d};
        id_pos_set(&g_ua_pos, id_, k, i);
        if (!unchanged && ua_bit_test(k)) ua_reg_changed_locked(k, id_);
    } else if (c && i < c->n) {
        id_pos_set(&g_ua_pos, id_, NULL, 0);
        c->e[i] = c->e[--c->n];
        if (i < c->n) id_pos_set(&g_ua_pos, c->e[i].id, k, i);   // the last entry moved into the hole
        if (!c->n) { nvn_hm_del(&g_ua_reg, &k); free(c); }
        if (ua_bit_test(k)) ua_reg_changed_locked(k, id_);
    }
    os_unfair_lock_unlock(&g_ua_reg_lk);
}
static int ua_compat_desc(const nvn_texdesc *a, int ba, const nvn_texdesc *b, int bb) {
    // Hardware delta-color-compression tags are format-specific on Tegra; two distinct COMPRESSIBLE
    // textures of different formats over the same pool address are transient render-graph aliases,
    // not bit-reinterpretation views (sRGB/linear twins already share one Metal texture).
    if ((a->flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) && (b->flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE)) return 0;
    return ba > 0 && bb > 0 && a->format != b->format && (uint64_t)a->width * (uint64_t)ba == (uint64_t)b->width * (uint64_t)bb && a->height == b->height;
}
// An ID is registered at one storage address (ua_reg_idx takes it out of the old one first), so the writer at that address alone decides its bit: a registration that
// does not match the latest writer has its bit cleared, which also drops the bit of a texture whose storage was written again in its own format.
static int ua_hot_add_locked(const ua_entry *w) {   // caller holds g_ua_reg_lk; returns 1 if any registered compatible alias exists at w->mem
    const ua_reg_cell *c = nvn_hm_get(&g_ua_reg, &w->mem);
    if (!c) return 0;
    int any = 0;
    for (uint32_t k = 0; k < c->n; k++) {
        if (!ua_compat_desc(&w->t.d, w->bpp, &c->e[k].d, c->e[k].bpp)) { ua_hot_clear(c->e[k].id); continue; }
        ua_hot_mark(c->e[k].id);
        any = 1;
    }
    return any;
}
static void ua_bdirty_push(ua_entry *e) {
    if (e->bdirty) return;
    e->bdirty = 1;
    if (g_nua_bdirty == g_cua_bdirty) { g_cua_bdirty = g_cua_bdirty ? g_cua_bdirty * 2 : 32; g_ua_bdirty = realloc_or_die(g_ua_bdirty, g_cua_bdirty * sizeof *g_ua_bdirty, "uncompressed alias bindless list"); }
    g_ua_bdirty[g_nua_bdirty++] = e->mem;
}
// Brings g_ua_hot up to date with the registration index (caller holds g_ua_reg_lk). Everything that sets bits from the index runs this first (ua_hot_refresh before a
// read, ua_note_write before it marks its storage's aliases), so a change is never applied over a bit a later state of the index already set.
static void ua_hot_catch_up_locked(void) {
    int whole = g_ua_reg_ev_over || g_ua_reg_seen == ~0ull;   // ~0: ua_drain_drops took writer entries away
    g_ua_reg_seen = atomic_load_explicit(&g_ua_reg_gen, memory_order_relaxed);   // changes are made under this lock
    if (!whole) {
        // only the registrations that changed: each ID's bit follows what is registered now at that address and the writer there (an ID that left has none);
        // a writer that gained a compatible alias is offered to the bindless tables again, as the whole walk does for every writer with one
        for (uint32_t i = 0; i < g_nua_reg_ev; i++) {
            const ua_reg_ev *v = &g_ua_reg_ev[i];
            ua_hot_clear(v->id);
            const ua_reg_cell *c = nvn_hm_get(&g_ua_reg, &v->mem);
            uint32_t k = ua_reg_find(c, v->mem, v->id);
            if (!c || k == c->n) continue;
            ua_entry *w = nvn_hm_get(&g_ua_wr, &v->mem);
            if (!w || !ua_compat_desc(&w->t.d, w->bpp, &c->e[k].d, c->e[k].bpp)) continue;
            ua_hot_mark(v->id);
            w->bsynced = 0; ua_bdirty_push(w);
        }
        g_nua_reg_ev = 0;
        return;
    }
    g_nua_reg_ev = 0; g_ua_reg_ev_over = 0;
    if (g_ua_hot_n) { memset(g_ua_hot, 0, g_ua_hot_words * sizeof *g_ua_hot); g_ua_hot_n = 0; }
    for (uint32_t i = 0; i < g_ua_wr.cap; i++) {
        ua_entry *e = g_ua_wr.vals[i];
        if (!e) continue;
        if (ua_hot_add_locked(e)) { e->bsynced = 0; ua_bdirty_push(e); }
    }
}
static void ua_hot_refresh(void) {
    if (atomic_load_explicit(&g_ua_reg_gen, memory_order_acquire) == g_ua_reg_seen) return;
    os_unfair_lock_lock(&g_ua_reg_lk);
    ua_hot_catch_up_locked();
    os_unfair_lock_unlock(&g_ua_reg_lk);
}
static void ua_drop_pool(const void *pool) {
    if (!pool) return;
    os_unfair_lock_lock(&g_ua_drop_lk);
    if (g_nua_drops == g_cua_drops) { g_cua_drops = g_cua_drops ? g_cua_drops * 2 : 16; g_ua_drops = realloc_or_die(g_ua_drops, g_cua_drops * sizeof *g_ua_drops, "uncompressed alias pool drops"); }
    g_ua_drops[g_nua_drops++] = pool;
    atomic_fetch_add_explicit(&g_ua_drop_n, 1, memory_order_release);
    os_unfair_lock_unlock(&g_ua_drop_lk);
}
static void ua_drain_drops(void) {
    if (!atomic_load_explicit(&g_ua_drop_n, memory_order_acquire)) return;
    const void *local[32]; uint32_t n = 0; const void **heap = NULL;
    os_unfair_lock_lock(&g_ua_drop_lk);
    n = g_nua_drops;
    if (n <= 32) { if (n) memcpy(local, g_ua_drops, n * sizeof *local); }
    else { heap = malloc(n * sizeof *heap); if (heap) memcpy(heap, g_ua_drops, n * sizeof *heap); else n = 0; }
    g_nua_drops = 0; atomic_store_explicit(&g_ua_drop_n, 0, memory_order_relaxed);
    os_unfair_lock_unlock(&g_ua_drop_lk);
    const void *const *pools = heap ? heap : local;
    int removed = 0;
    for (uint32_t i = 0; i < g_ua_wr.cap;) {
        ua_entry *e = g_ua_wr.vals[i];
        if (!e) { i++; continue; }
        int hit = 0; for (uint32_t j = 0; j < n && !hit; j++) hit = e->pool == pools[j];
        if (hit) { const void *k = e->mem; free(nvn_hm_del(&g_ua_wr, &k)); removed = 1; }
        else i++;
    }
    if (removed) {
        for (int i = 0; i < 64; i++) atomic_store_explicit(&g_ua_bits[i], 0, memory_order_relaxed);
        g_nua_bdirty = 0;
        for (uint32_t i = 0; i < g_ua_wr.cap; i++) {
            ua_entry *e = g_ua_wr.vals[i]; if (!e) continue;
            ua_bit_set(e->mem);
            if (e->bdirty) {
                if (g_nua_bdirty == g_cua_bdirty) { g_cua_bdirty = g_cua_bdirty ? g_cua_bdirty * 2 : 32; g_ua_bdirty = realloc_or_die(g_ua_bdirty, g_cua_bdirty * sizeof *g_ua_bdirty, "uncompressed alias bindless list"); }
                g_ua_bdirty[g_nua_bdirty++] = e->mem;
            }
        }
        g_ua_reg_seen = ~0ull;
    }
    free(heap);
}
static void ua_upgrade(id<MTLTexture> old_base, id<MTLTexture> new_base) {
    if (!old_base || !new_base || old_base == new_base) return;
    NvUaStamp *st = objc_getAssociatedObject(old_base, &g_ua_stamp_key);
    if (st) {
        NvUaStamp *ns = [NvUaStamp new]; ns->mem = st->mem; ns->gen = st->gen;
        objc_setAssociatedObject(new_base, &g_ua_stamp_key, ns, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    }
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) return;
    void *ob = (__bridge void *)old_base, *nb = (__bridge void *)new_base;
    for (uint32_t i = 0; i < g_ua_wr.cap; i++) {
        ua_entry *e = g_ua_wr.vals[i];
        if (e && e->root == ob) e->root = nb;
    }
}
static void ua_stamp_set(id<MTLTexture> rm, const void *mem, uint64_t gen) {
    NvUaStamp *st = objc_getAssociatedObject(rm, &g_ua_stamp_key);
    if (!st) { st = [NvUaStamp new]; objc_setAssociatedObject(rm, &g_ua_stamp_key, st, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    st->mem = mem; st->gen = gen;
}
enum { UA_PEND = 64 };
typedef struct { tex_t t; uint64_t bar; uint8_t from_rt, cleared, zero_clear; } ua_pend_ent;
static ua_pend_ent g_ua_pend[UA_PEND];
static void ua_sync_tex(const tex_t *r, id<MTLTexture> rm0, const ua_entry *w0, int reason) {
    if (!bcp_on() || !rm0 || !w0 || !g_cb) return;
    // Snapshot *w0 before any rp_end() / ua_drain_drops(), which can free or mutate g_ua_wr entries.
    ua_entry w = *w0;
    id<MTLTexture> rm = rm0; while (rm.parentTexture) rm = rm.parentTexture;
    if ((__bridge void *)rm == w.root) return;
    NvUaStamp *st = objc_getAssociatedObject(rm, &g_ua_stamp_key);
    if (st && st->mem == w.mem && st->gen == w.gen) return;
    // If a render pass is open and this sync will blit (or the pass has pending writes at w.mem),
    // end the pass before choosing what to copy so ua_flush(1) / ua_drain_drops() publish the
    // pass's final writer at w.mem first. Also refresh from g_ua_wr in case an earlier sync in
    // the same batch already ended the pass and updated g_ua_wr[w.mem].
    if (g_enc) {
        int pend_hit = 0;
        for (int i = 0; i < g_nua_pend && !pend_hit; i++) pend_hit = g_ua_pend[i].t.mem == w.mem;
        id<MTLTexture> wm0 = w.zero_clear ? nil : bcp_have(&w.t);
        int will_blit = w.zero_clear ? (mtl_pf_bytes(rm.pixelFormat) != 0) : (wm0 && wm0 != rm && fam_is_valid(wm0));
        if (!will_blit && !pend_hit) return;
        g_blit_splits++;
        rp_end();
    }
    ua_drain_drops();
    const ua_entry *now = nvn_hm_get(&g_ua_wr, &w.mem);
    if (!now) return;
    w = *now;
    if ((__bridge void *)rm == w.root) return;
    if (reason == UA_RSN_CLEAR && !w.is_clear) return;
    if (r && !ua_compat_desc(&w.t.d, w.bpp, &r->d, ua_kind_desc(&r->d))) return;
    st = objc_getAssociatedObject(rm, &g_ua_stamp_key);
    if (st && st->mem == w.mem && st->gen == w.gen) return;
    if (w.zero_clear) {
        size_t bpp = mtl_pf_bytes(rm.pixelFormat);
        size_t row = (size_t)rm.width * bpp;
        id<MTLBuffer> zb = bpp ? zero_buf(row) : nil;
        if (!zb) return;
        NSUInteger step = MAX((NSUInteger)1, MIN(rm.height, (NSUInteger)(zb.length / row)));
        for (NSUInteger y = 0; y < rm.height; y += step) {
            NSUInteger n = MIN(step, rm.height - y);
            enc_b_copy_buffer_texture(blit(), zb, 0, row, row * n, MTLSizeMake(rm.width, n, 1), rm, 0, 0, MTLOriginMake(0, y, 0));
        }
        atomic_fetch_add_explicit(&g_ua_zero_fills, 1, memory_order_relaxed);
    } else {
        id<MTLTexture> wm = bcp_have(&w.t);
        if (!wm || wm == rm || !fam_is_valid(wm)) return;
        if (!bcp_blocks(wm, 0, 0, 0, 0, BCP_WHOLE, BCP_WHOLE, rm, 0, 0, 0, 0)) return;
    }
    ua_stamp_set(rm, w.mem, w.gen);
    fam_mark_valid(rm);
    if (r) gsb_store(r, rm, 0, 0, 1, &(NVNcopyRegion){0, 0, 0, (int)rm.width, (int)rm.height, 1});
    atomic_fetch_add_explicit(&g_ua_copies, 1, memory_order_relaxed);
    if (reason >= 0 && reason < UA_RSN_N) atomic_fetch_add_explicit(&g_ua_copies_by[reason], 1, memory_order_relaxed);
    static int nl;
    if (nl++ < 8) {
        static const char *const rn[UA_RSN_N] = {"read", "clear-before-write", "bindless"};
        MLOG("uncompressed alias (%s%s): ser=%llu (%ux%u format %#x) → ser=%llu (%ux%u format %#x)", rn[reason >= 0 && reason < UA_RSN_N ? reason : 0],
             w.zero_clear ? ", zero-fill" : "", (unsigned long long)w.t.serial, w.t.d.width, w.t.d.height, w.t.d.format,
             r ? (unsigned long long)r->serial : 0ull, r ? r->d.width : (unsigned)rm.width, r ? r->d.height : (unsigned)rm.height, r ? r->d.format : 0u);
    }
    PD("t uncompressed alias (%d%s): ser=%llu → ser=%llu %lux%lu", reason, w.zero_clear ? ",z" : "", (unsigned long long)w.t.serial, r ? (unsigned long long)r->serial : 0ull, (unsigned long)rm.width, (unsigned long)rm.height);
}
static void ua_before_read(const tex_t *t, id<MTLTexture> mt) {
    if (!bcp_on() || !t || !t->mem) return;
    ua_drain_drops();
    if (!g_ua_wr.n || !ua_bit_test(t->mem)) return;
    int bpp = ua_kind(t); if (!bpp) return;
    const ua_entry *w = nvn_hm_get(&g_ua_wr, &t->mem);
    if (!w || !ua_compat_desc(&w->t.d, w->bpp, &t->d, bpp)) return;
    const ua_entry ws = *w;
    id<MTLTexture> rm = mt ? mt : tex_mtl_replay(t);
    ua_sync_tex(t, rm, &ws, UA_RSN_DIRECT);
}
static void ua_before_write_only(const tex_t *t, id<MTLTexture> mt) {
    if (!bcp_on() || !t || !t->mem) return;
    ua_drain_drops();
    if (!g_ua_wr.n || !ua_bit_test(t->mem)) return;
    int bpp = ua_kind(t); if (!bpp) return;
    const ua_entry *w = nvn_hm_get(&g_ua_wr, &t->mem);
    if (!w || !w->is_clear || !ua_compat_desc(&w->t.d, w->bpp, &t->d, bpp)) return;
    const ua_entry ws = *w;
    id<MTLTexture> rm = mt ? mt : tex_mtl_replay(t);
    ua_sync_tex(t, rm, &ws, UA_RSN_CLEAR);
}
static void ua_note_write_ex(const tex_t *t, id<MTLTexture> mt0, int is_clear, int zero_clear, uint64_t bar) {
    if (bar != ~0ull) tex_wf_note_tex(mt0);
    if (!bcp_on() || !t || !t->mem || !mt0) return;
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) return;
    ua_drain_drops();
    int bpp = ua_kind(t); if (!bpp) return;
    id<MTLTexture> mt = mt0; while (mt.parentTexture) mt = mt.parentTexture;
    ua_entry *e = nvn_hm_get(&g_ua_wr, &t->mem);
    if (!e) {
        e = calloc(1, sizeof *e);
        if (!e) MDIE("uncompressed alias writer entry");
        e->mem = t->mem;
        nvn_hm_put(&g_ua_wr, &e->mem, e);
        ua_bit_set(e->mem);
    }
    e->pool = t->pool; e->t = *t; e->root = (__bridge void *)mt; e->bpp = bpp; e->gen = ++g_ua_gen;
    e->bar = bar; e->sub = g_sub_serial;
    e->is_clear = (uint8_t)(is_clear != 0); e->zero_clear = (uint8_t)(is_clear && zero_clear); e->bsynced = 0;
    NvUaStamp *st = objc_getAssociatedObject(mt, &g_ua_stamp_key);
    if (st) { st->mem = e->mem; st->gen = e->gen; }
    os_unfair_lock_lock(&g_ua_reg_lk);
    if (g_nua_reg_ev || g_ua_reg_ev_over || g_ua_reg_seen == ~0ull) ua_hot_catch_up_locked();
    int has_alias = ua_hot_add_locked(e);
    os_unfair_lock_unlock(&g_ua_reg_lk);
    if (has_alias) ua_bdirty_push(e);
}
static void ua_note_write(const tex_t *t, id<MTLTexture> mt0, int is_clear, int zero_clear) { ua_note_write_ex(t, mt0, is_clear, zero_clear, g_fb_bar); }
static void ua_note_cpu_write(const tex_t *t, id<MTLTexture> mt0) { ua_note_write_ex(t, mt0, 0, 0, ~0ull); }
static void ua_pend_add(const tex_t *t, id<MTLTexture> mt, int from_rt, int cleared, int zero_clear, uint64_t bar) {
    if (!bcp_on() || !t || !t->mem || !mt || !ua_kind(t)) return;
    for (int i = 0; i < g_nua_pend; i++) {
        if (g_ua_pend[i].t.serial == t->serial && g_ua_pend[i].t.mem == t->mem && g_ua_pend[i].from_rt == from_rt) {
            g_ua_pend[i].cleared |= (uint8_t)(cleared != 0);
            g_ua_pend[i].zero_clear &= (uint8_t)(zero_clear != 0);
            g_ua_pend[i].bar = bar;
            return;
        }
    }
    if (g_nua_pend == UA_PEND) { RED_ONCE(203, "uncompressed alias: more than %d targets written in one pass; ser=%llu is not tracked", UA_PEND, (unsigned long long)t->serial); return; }
    g_ua_pend[g_nua_pend++] = (ua_pend_ent){.t = *t, .bar = bar, .from_rt = (uint8_t)(from_rt != 0), .cleared = (uint8_t)(cleared != 0), .zero_clear = (uint8_t)(cleared && zero_clear)};
}
static void ua_flush(int from_pass) {
    int n = g_nua_pend; g_nua_pend = 0;
    int clear_only = from_pass && g_stat_draw == g_ua_rp_draws;
    for (int i = 0; i < n; i++) {
        const ua_pend_ent *p = &g_ua_pend[i];
        if (p->from_rt && !p->cleared && clear_only) continue;   // loaded render attachment with zero draws wrote nothing
        id<MTLTexture> m = bcp_have(&p->t);
        if (!m) continue;
        int ic = p->from_rt && p->cleared && clear_only;
        uint64_t bar = p->from_rt ? (clear_only ? p->bar : g_ua_rp_bar) : p->bar;
        ua_note_write_ex(&p->t, m, ic, ic && p->zero_clear, bar);
    }
}
static int ua_active_rt_mem(const void *mem) {
    if (!mem || !R.has_rt) return 0;
    for (int i = 0; i < R.rt.n && i < 8; i++) {
        if (!R.rt.color[i] || R.rt.color[i]->mem != mem) continue;
        if (R.rt.has_cview[i] && R.rt.cview[i].set_levels && R.rt.cview[i].base_level) continue;
        return 1;
    }
    return 0;
}
static void ua_prepare_bindless(uint8_t bmask, int in_draw) {
    if (!bcp_on() || !bmask || !g_nua_bdirty) return;
    ua_drain_drops();
    uint32_t nb = g_nua_bdirty;
    const void *local[32]; const void **list = nb <= 32 ? local : malloc(nb * sizeof *list);
    if (!list) return;
    memcpy(list, g_ua_bdirty, nb * sizeof *list);
    g_nua_bdirty = 0;
    struct { tex_t t; ua_entry w; } bh[32]; int nbh = 0;
    os_unfair_lock_lock(&g_rmu);
    if (g_seen_buf) { int pw = g_pool_walk; g_pool_walk = 1; pool_seen_scan(); g_pool_walk = pw; }
    for (uint32_t i = 0; i < nb; i++) {
        ua_entry *w = nvn_hm_get(&g_ua_wr, &list[i]);
        if (!w) continue;
        // Do not sync a texture's storage to bindless aliases while it is an active level-0 colour attachment of the current draw:
        // ua_sync_tex's blit() would end the open pass, ua_flush(1) would immediately re-mark the same attachment dirty with a newer gen,
        // and every subsequent bindless draw in the pass would repeat the blit and collapse the pass into one-draw passes.
        // Leave it dirty so the first draw or dispatch after rendering to this target finishes syncs it once.
        if (in_draw && ua_active_rt_mem(w->mem)) {
            g_ua_bdirty[g_nua_bdirty++] = w->mem;
            continue;
        }
        // A GPU write in the current submission is not visible through bindless pools until a
        // cache-invalidating barrier (g_fb_bar) or a new submission (g_sub_serial).
        if (w->bar == g_fb_bar && w->sub == g_sub_serial) {
            g_ua_bdirty[g_nua_bdirty++] = w->mem;
            continue;
        }
        if (!(bmask & (uint8_t)~w->bsynced)) {
            g_ua_bdirty[g_nua_bdirty++] = w->mem;
            continue;
        }
        os_unfair_lock_lock(&g_ua_reg_lk);
        ua_reg_cell *c = nvn_hm_get(&g_ua_reg, &w->mem);
        int cids[32]; int ncids = 0;
        for (uint32_t k = 0; c && k < c->n && ncids < 32; k++) {
            if (ua_compat_desc(&w->t.d, w->bpp, &c->e[k].d, c->e[k].bpp)) cids[ncids++] = c->e[k].id;
        }
        os_unfair_lock_unlock(&g_ua_reg_lk);
        int keep = 0;
        for (int k = 0; k < ncids; k++) {
            int tid = cids[k];
            if (tid < S.tex_base || tid >= g_ntreg || !g_treg[tid].ok || g_treg[tid].gone || g_treg[tid].retired) continue;
            const treg_t *rr = &g_treg[tid];
            const tex_t *rt = &rr->t;
            int bb = ua_kind_desc(&rt->d);
            if (!ua_compat_desc(&w->t.d, w->bpp, &rt->d, bb)) continue;
            int fmt = rr->has_v && rr->v.set_format ? rr->v.format : rt->d.format;
            uint32_t mpf = 0; nvn_fmt_to_mtl(fmt, &mpf, NULL);
            int dpf = mtl_pf_dpf((MTLPixelFormat)mpf) & 3;
            // For NVN_RB_TEXP, only sync texture IDs the GPU has actually sampled through a 2D bindless pool table
            // (pool_seen_t, the same GPU-observed read mask pool_gpu uses). When g_seen_buf has not been allocated yet
            // (unit tests or before any bindless table ran), fall back to syncing every live compatible pool entry.
            int tex_seen = !g_seen_buf || pool_seen_t(tid, (int)MTLTextureType2D);
            int hit_tex = (bmask & (1u << dpf)) != 0 && tex_seen;
            int hit_img = (bmask & (1u << (4 + dpf))) != 0 && (rt->d.flags & NVN_TEXTURE_FLAGS_IMAGE) != 0;
            if (!hit_tex && !hit_img) {
                if (tex_seen || (rt->d.flags & NVN_TEXTURE_FLAGS_IMAGE)) keep = 1;
                continue;
            }
            if (rr->view) {
                id<MTLTexture> v = (__bridge id<MTLTexture>)rr->view;
                while (v.parentTexture) v = v.parentTexture;
                if ((__bridge void *)v == w->root) continue;
                NvUaStamp *st = objc_getAssociatedObject(v, &g_ua_stamp_key);
                if (st && st->mem == w->mem && st->gen == w->gen) continue;
            }
            int dup = 0;
            for (int j = 0; j < nbh && !dup; j++) dup = bh[j].t.serial == rt->serial && bh[j].t.mem == rt->mem;
            if (!dup && nbh < 32) bh[nbh++] = (__typeof__(bh[0])){*rt, *w};
        }
        w->bsynced |= bmask;
        if (keep) g_ua_bdirty[g_nua_bdirty++] = w->mem;
        else w->bdirty = 0;
    }
    os_unfair_lock_unlock(&g_rmu);
    for (int j = 0; j < nbh; j++) {
        id<MTLTexture> rm = tex_mtl_replay(&bh[j].t);
        ua_sync_tex(&bh[j].t, rm, &bh[j].w, UA_RSN_BINDLESS);
    }
    if (list != local) free(list);
}
static inline void ua_collect_tid(int tid, tex_t *hits, int *nh, int max_hits) {   // caller holds g_rmu
    if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok || g_treg[tid].gone) return;
    const tex_t *t = &g_treg[tid].t;
    if (!t->mem || !ua_bit_test(t->mem)) return;
    const ua_entry *w = nvn_hm_get(&g_ua_wr, &t->mem);
    if (!w || w->t.d.format == t->d.format) return;
    int bb = ua_kind_desc(&t->d);
    if (!ua_compat_desc(&w->t.d, w->bpp, &t->d, bb)) return;
    if (g_treg[tid].view) {
        id<MTLTexture> v = (__bridge id<MTLTexture>)g_treg[tid].view;
        while (v.parentTexture) v = v.parentTexture;
        if ((__bridge void *)v == w->root) return;
        NvUaStamp *st = objc_getAssociatedObject(v, &g_ua_stamp_key);
        if (st && st->mem == w->mem && st->gen == w->gen) return;
    }
    for (int i = 0; i < *nh; i++) if (hits[i].serial == t->serial && hits[i].mem == t->mem) return;
    if (*nh < max_hits) hits[(*nh)++] = *t;
}
static void ua_flush_tids(const int *tids, int ntids, tex_t *hits, int *nh, int max_hits) {
    if (!ntids) return;
    os_unfair_lock_lock(&g_rmu);
    for (int i = 0; i < ntids; i++) ua_collect_tid(tids[i], hits, nh, max_hits);
    os_unfair_lock_unlock(&g_rmu);
}
static inline void ua_push_tid(int tid, int *tids, int *ntids, int cap, tex_t *hits, int *nh, int max_hits) {
    if (__builtin_expect(!ua_hot_test(tid), 1)) return;
    tids[(*ntids)++] = tid;
    if (*ntids == cap) { ua_flush_tids(tids, *ntids, hits, nh, max_hits); *ntids = 0; }
}
static void ua_prepare_stage(NvShader *sh, int st, int *tids, int *ntids, int cap, tex_t *hits, int *nh, int max_hits, uint8_t *bindless) {
    const uint8_t *tl; int nt = sh_tex_list(sh, &tl);
    for (int i = 0; i < nt; i++) {
        const nvn_rbind *b = &sh->rf.b[tl[i]];
        switch (b->kind) {
            case NVN_RB_TEX:
                if (b->dtt == MTLTextureType2D) ua_push_tid(bound_tex_id(bound_tex(st, b->reg)), tids, ntids, cap, hits, nh, max_hits);
                break;
            case NVN_RB_TEXU:
                if (b->dtt != MTLTextureType2D) break;
                if (!b->n) ua_push_tid(ubo_tex_id(ubo_bind_handle(st, b)), tids, ntids, cap, hits, nh, max_hits);
                else for (int k = 0; k < b->n; k++) ua_push_tid(ubo_tex_id(ubo_handle(st, b->reg, b->off + 8 * k)), tids, ntids, cap, hits, nh, max_hits);
                break;
            case NVN_RB_TEXD:
                if (b->dtt != MTLTextureType2D) break;
                for (int k = 0; k < b->n; k++) {
                    uint64_t hk = k < 128 ? (S.tex[st][k] ? S.tex[st][k] : S.tex[st][NVN_SEPTEX_SLOT0 + k]) : 0;
                    ua_push_tid(bound_tex_id(bound_handle(hk)), tids, ntids, cap, hits, nh, max_hits);
                }
                break;
            case NVN_RB_TEXA:
                if (b->dtt != MTLTextureType2D) break;
                for (int k = 0; k < b->n; k++) ua_push_tid(bound_tex_id(c2_handle(st, b->off + 8u * k)), tids, ntids, cap, hits, nh, max_hits);
                break;
            case NVN_RB_IMG:
                if (!b->rw && !b->atom && b->reg < 32 && b->dtt == MTLTextureType2D) ua_push_tid(bound_tex_id(bound_img(st, b->reg)), tids, ntids, cap, hits, nh, max_hits);
                break;
            case NVN_RB_IMGU:
                if (!b->rw && !b->atom && b->dtt == MTLTextureType2D) ua_push_tid(ubo_tex_id(ubo_handle(st, b->reg, b->off)), tids, ntids, cap, hits, nh, max_hits);
                break;
            case NVN_RB_IMGQ:
                if (!b->rw && !b->atom && b->dtt == MTLTextureType2D) ua_push_tid(ubo_tex_id(push_handle(st, b->off)), tids, ntids, cap, hits, nh, max_hits);
                break;
            case NVN_RB_TEXH: {
                if (b->dtt != MTLTextureType2D || b->reg >= 16) break;
                const p_bind_buf *u = &S.ubo[st][b->reg];
                uint32_t bytes = u->addr && u->size > b->off ? (uint32_t)MIN(u->size - b->off, 65536u) & ~7u : 0;
                static uint8_t hbuf[65536];
                for (uint32_t off = 0; off < bytes; off += 4096) ubo_read(st, b->reg, b->off + off, MIN(bytes - off, 4096u), hbuf + off);
                const uint32_t *hw = (const uint32_t *)hbuf;
                for (uint32_t k = 0; k < bytes / 8; k++) if (hw[k * 2]) ua_push_tid(ubo_tex_id(hw[k * 2]), tids, ntids, cap, hits, nh, max_hits);
                break;
            }
            case NVN_RB_TEXP:
                if (b->dtt == MTLTextureType2D) *bindless |= (uint8_t)(1u << (b->dpf & 3));
                break;
            case NVN_RB_IMGP:
                if (b->dtt == MTLTextureType2D) *bindless |= (uint8_t)(1u << (4 + (b->dpf & 3)));
                break;
            default: break;
        }
    }
}
static void ua_prepare_prog(NvProg *pr, unsigned stages) {
    if (!bcp_on() || !pr) return;
    ua_drain_drops();
    if (!g_ua_wr.n) return;
    ua_hot_refresh();
    if (!g_ua_hot_n) return;
    int tids[64]; int ntids = 0;
    tex_t hits[32]; int nh = 0; uint8_t bindless = 0;
    for (int st = 0; st < 6; st++) {
        if (!(stages & (1u << st))) continue;
        __unsafe_unretained NvShader *sh = pr->sh[st]; if (!sh) continue;
        ua_prepare_stage(sh, st, tids, &ntids, 64, hits, &nh, 32, &bindless);
    }
    ua_flush_tids(tids, ntids, hits, &nh, 32);
    for (int i = 0; i < nh; i++) ua_before_read(&hits[i], nil);
    if (bindless && g_nua_bdirty) ua_prepare_bindless(bindless, 1);
}
static void ua_prepare_shader(NvShader *sh, int st) {
    if (!bcp_on() || !sh) return;
    ua_drain_drops();
    if (!g_ua_wr.n) return;
    ua_hot_refresh();
    if (!g_ua_hot_n) return;
    int tids[64]; int ntids = 0;
    tex_t hits[32]; int nh = 0; uint8_t bindless = 0;
    ua_prepare_stage(sh, st, tids, &ntids, 64, hits, &nh, 32, &bindless);
    ua_flush_tids(tids, ntids, hits, &nh, 32);
    for (int i = 0; i < nh; i++) ua_before_read(&hits[i], nil);
    if (bindless && g_nua_bdirty) ua_prepare_bindless(bindless, 0);
}
// A texture view's format override for CopyTextureToTexture / DownsampleTextureView: NVN2's CopyTextureToTexture honors srcView / dstView formats before
// comparing source and destination formats (Fallout 4 composes faces into RGBA8 targets and copies every mip into an RGBA8_SRGB texture through an RGBA8
// destination view, keeping the stored bytes rather than re-encoding sRGB). An sRGB ↔ linear twin view needs no PixelFormatView usage (tex_need_pfv == 0)
// and works on compressed formats too; other equal-size uncompressed reinterpretations upgrade the base texture on demand.
static id<MTLTexture> copy_t2t_view_fmt(const tex_t *t, id<MTLTexture> *base_io, const view_t *v, int has_v) {
    id<MTLTexture> base = *base_io;
    if (!base || !has_v || !v->set_format) return base;
    uint32_t pf = 0; uint8_t swz[4];
    if (!nvn_fmt_to_mtl(v->format, &pf, swz) || !pf || (MTLPixelFormat)pf == base.pixelFormat) return base;
    MTLPixelFormat want = (MTLPixelFormat)pf;
    if (tex_need_pfv(base.pixelFormat, want)) {
        if (mtl_fmt_block(base.pixelFormat) || mtl_fmt_block(want)) return base;
        size_t nb = mtl_pf_bytes(base.pixelFormat);
        if (!nb || nb != mtl_pf_bytes(want)) return base;
        if (!(base.usage & MTLTextureUsagePixelFormatView)) { base = tex_upgrade_pfv(t, base, want); *base_io = base; }
        if (!(base.usage & MTLTextureUsagePixelFormatView)) return base;
    }
    id<MTLTexture> vt = [base newTextureViewWithPixelFormat:want];
    if (!vt) return base;
    defer_obj_unref(vt);
    return vt;
}
// GPU: texture -> texture (previously mislisted as a no-op, 3 times per frame on the character select page). Same size, not mirrored, same format -> blit layer by layer; the other semantics (scaling with filtering, mirroring, format change) cannot be expressed by blit: report a failure, to be implemented
static void rp_defer_clears_or_flush(void) {
    if (g_enc) rp_end();
    else {
        int pend = R.clear_d || R.clear_s; for (int i = 0; i < 8; i++) pend |= R.clear_c[i];
        if (pend) { if (g_cb) lc_push(); else rp_flush(); }
    }
}
static id<MTLTexture> copy_t2t_enc(const p_copy_t2t *c) {
    if (!c->src || !c->dst) return nil;
    rp_defer_clears_or_flush();
    unsigned sl = c->has_sv && c->sv.set_levels ? c->sv.base_level : 0, dl = c->has_dv && c->dv.set_levels ? c->dv.base_level : 0;
    unsigned sz0 = c->has_sv && c->sv.set_layers ? c->sv.min_layer : 0, dz0 = c->has_dv && c->dv.set_layers ? c->dv.min_layer : 0;
    sub_haz_tex(c->src, SUB_HAZ_LC | SUB_HAZ_RTMD_ALIAS);
    id<MTLTexture> s = tex_mtl_all(c->src);
    PD("T src=%llu dst=%llu %dx%dx%d→%dx%dx%d flags=%#x", c->src->serial, c->dst->serial, c->sr.width, c->sr.height, c->sr.depth, c->dr.width, c->dr.height, c->dr.depth, c->flags);
    if (!s) return nil;
    if (!tex_level_ok(s, sl, "texture copy source")) return nil;
    if (sl == 0) ua_before_read(c->src, s);
    if (g_nlc) {
        tex_t pair0;
        uint32_t dw = MAX(c->dst->d.width >> dl, 1u), dh = MAX(c->dst->d.height >> dl, 1u);
        uint32_t nz = (c->flags & DM_COPY_RESOLVE) ? 1u : (uint32_t)(c->dr.depth ? c->dr.depth : 1);
        uint32_t z0 = dz0 + ((c->flags & DM_COPY_RESOLVE) ? 0u : (uint32_t)c->dr.zoffset);
        int full_d = (c->flags & DM_COPY_RESOLVE)
            ? (MAX(c->src->d.width >> sl, 1u) >= dw && MAX(c->src->d.height >> sl, 1u) >= dh)
            : (!c->dr.xoffset && !c->dr.yoffset && (uint32_t)c->dr.width == dw && (uint32_t)c->dr.height == dh);
        if (full_d && c->dst->d.target != NVN_TEXTURE_TARGET_3D && !nvn_fmt_bc(c->dst->d.format)
            && !tex_storage_overlap(c->src, c->dst) && !bcp_find(c->dst, &pair0)) {
            int copies_stencil = !(c->flags & (DM_COPY_RESOLVE | 0x1f)) && c->src->d.format == c->dst->d.format
                && c->src->d.samples == c->dst->d.samples && c->sr.width == c->dr.width && c->sr.height == c->dr.height;
            int dropped = 0;
            for (int gi = 0; gi < g_nlc; gi++) {
                lc_group *g = &g_lc[gi];
                for (int i = 0; i < 8; i++) if (g->clear_c[i] && g->rt.color[i]->serial == c->dst->serial) {
                    uint64_t ser; int lv, sx; rt_sub(&g->rt, i, &ser, &lv, &sx);
                    uint32_t nl = rt_view_layers(g->rt.color[i], &g->rt.cview[i], g->rt.has_cview[i], lv, sx);
                    if ((unsigned)lv == dl && (uint32_t)sx >= z0 && (uint32_t)sx + nl <= z0 + nz) { g->clear_c[i] = 0; dropped = 1; }
                }
                if ((g->clear_d || g->clear_s) && g->rt.depth->serial == c->dst->serial) {
                    uint64_t ser; int lv, sx; rt_sub(&g->rt, 8, &ser, &lv, &sx);
                    uint32_t nl = rt_view_layers(g->rt.depth, &g->rt.dview, g->rt.has_dview, lv, sx);
                    if ((unsigned)lv == dl && (uint32_t)sx >= z0 && (uint32_t)sx + nl <= z0 + nz) {
                        if (g->clear_d) { g->clear_d = 0; dropped = 1; }
                        if (g->clear_s && copies_stencil) { g->clear_s = 0; dropped = 1; }
                    }
                }
            }
            if (dropped) lc_compact();
        }
        lc_land_tex(c->dst);
    }
    sub_haz_tex(c->dst, SUB_HAZ_RTMD_TEX);
    if (bc_alias_copy(c, s, sl, sz0, dl, dz0)) return nil;   // the destination aliases a compressed texture without a texture of its own, or at a level its host texture lacks: the bytes go straight to the compressed side (see bc_alias_copy)
    id<MTLTexture> d = tex_mtl_all(c->dst); sparse_gpu_wrote(c->dst); tu_wrote(d);
    if (!d || !tex_level_ok(d, dl, "texture copy destination")) return nil;
    { tex_t pair; bcp_before(c->dst, d, &pair); }   // a side of a compressed-alias pair: filled first, the copied region goes into its other side after (copy_t2t)
    int fam_full_d = (c->flags & DM_COPY_RESOLVE)
        ? (MAX(s.width >> sl, 1ul) >= MAX(d.width >> dl, 1ul) && MAX(s.height >> sl, 1ul) >= MAX(d.height >> dl, 1ul))
        : (!c->dr.xoffset && !c->dr.yoffset && (NSUInteger)c->dr.width == MAX(d.width >> dl, 1ul) && (NSUInteger)c->dr.height == MAX(d.height >> dl, 1ul));
    if (dl == 0 && !fam_full_d) ua_before_read(c->dst, d);
    if (!fam_is_valid(s)) {
        if (fam_full_d) { fam_clear_whole(d); return d; }
        fam_prepare_write(d, 0);
        size_t dbpp = mtl_pf_bytes(d.pixelFormat);
        if (dbpp && c->dst->d.target != 2 && c->dr.width > 0 && c->dr.height > 0) {
            size_t row = (size_t)c->dr.width * dbpp; id<MTLBuffer> zb = zero_buf(row);
            if (zb) {
                NSUInteger step = MAX((NSUInteger)1, MIN((NSUInteger)c->dr.height, (NSUInteger)(zb.length / row)));
                int nz0 = c->dr.depth ? c->dr.depth : 1;
                for (int z = 0; z < nz0; z++) for (NSUInteger y = 0; y < (NSUInteger)c->dr.height; y += step) {
                    NSUInteger n = MIN(step, (NSUInteger)c->dr.height - y);
                    enc_b_copy_buffer_texture(blit(), zb, 0, row, row * n, MTLSizeMake((NSUInteger)c->dr.width, n, 1), d, dz0 + c->dr.zoffset + z, dl, MTLOriginMake((NSUInteger)c->dr.xoffset, (NSUInteger)c->dr.yoffset + y, 0));
                }
            }
        }
        return d;
    }
    if (!fam_full_d && fam_owner(s, NULL) != fam_owner(d, NULL)) fam_prepare_write(d, 0);
    id<MTLTexture> s_base = s, d_base = d;
    int same_tex = (s_base == d_base);
    s = copy_t2t_view_fmt(c->src, &s_base, &c->sv, c->has_sv);
    if (same_tex) d_base = s_base;
    id<MTLTexture> d_base0 = d_base;
    d = copy_t2t_view_fmt(c->dst, &d_base, &c->dv, c->has_dv);
    if (same_tex && d_base != d_base0) { s_base = d_base; s = copy_t2t_view_fmt(c->src, &s_base, &c->sv, c->has_sv); }
    if (c->flags & DM_COPY_RESOLVE) {   // Downsample: multisample resolve into the single-sample destination (depth takes sample 0); with equal sample counts it is a plain whole copy
        NSUInteger sw = MAX(s.width >> sl, 1ul), sh = MAX(s.height >> sl, 1ul), dw = MAX(d.width >> dl, 1ul), dh = MAX(d.height >> dl, 1ul);
        if (s.sampleCount == d.sampleCount && s.pixelFormat == d.pixelFormat && sw == dw && sh == dh) {
            enc_b_copy_texture(blit(), s, sz0, sl, MTLOriginMake(0, 0, 0), MTLSizeMake(sw, sh, 1), d, dz0, dl, MTLOriginMake(0, 0, 0));
            return d_base;
        }
        // A single-sample source: a filtered scale of the whole level into the destination, converting the format (Bayonetta 2, SDK 3.6: 320x176 → 80x48 RGBA8 every frame, a quarter of
        // its 1280x720 frame and a quarter of that, rounded up to 16; and its 1280x720 BGRA8 frame into an RGBA8 texture of the same size), drawn as a scaling copy with bilinear filtering
        if (s.sampleCount == 1 && d.sampleCount == 1 && c->src->d.target != 2 && c->dst->d.target != 2) {
            if (!(d_base.usage & MTLTextureUsageRenderTarget) && !mtl_fmt_block(d_base.pixelFormat) && !fmt_int_or_ds(d_base.pixelFormat)) {
                d_base = tex_upgrade(c->dst, d_base, MTLTextureUsageRenderTarget, d_base.pixelFormat);
                d = copy_t2t_view_fmt(c->dst, &d_base, &c->dv, c->has_dv);
                if (same_tex) { s_base = d_base; s = copy_t2t_view_fmt(c->src, &s_base, &c->sv, c->has_sv); }
            }
            NVNcopyRegion sr = {0, 0, 0, (int)sw, (int)sh, 1}, dr = {0, 0, 0, (int)dw, (int)dh, 1};
            if (copy_t2t_draw(s, d, sl, sz0, dl, dz0, &sr, &dr, !fmt_int_or_ds(s.pixelFormat), 0)) return d_base;
        }
        if (s.sampleCount <= 1 || d.sampleCount != 1 || s.pixelFormat != d.pixelFormat) {
            RED_ONCE(72, "Downsample case not implemented: %lux%lu %lu samples format %lu → %lux%lu %lu samples format %lu", (unsigned long)s.width, (unsigned long)s.height, (unsigned long)s.sampleCount,
                     (unsigned long)s.pixelFormat, (unsigned long)d.width, (unsigned long)d.height, (unsigned long)d.sampleCount, (unsigned long)d.pixelFormat);
            return nil;
        }
        // Metal requires the resolve target to match the multisample source's dimensions. When a game resolves between different sizes (e.g. handheld mode resolving
        // a 1920x1080 4x render target into 1280x720: Digimon Story Time Stranger, issue #872), resolve into a cached private staging texture of the source's size
        // and blit the common (0, 0) corner unscaled into the destination.
        id<MTLTexture> rdst = d; unsigned rdl = dl, rdz = dz0;
        if (sw != dw || sh != dh) {
            static id<MTLTexture> stage[4]; static int stage_n;
            id<MTLTexture> st = nil;
            for (int i = 0; i < stage_n; i++)
                if (stage[i].width == sw && stage[i].height == sh && stage[i].pixelFormat == s.pixelFormat) { st = stage[i]; break; }
            if (!st) {
                MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:s.pixelFormat width:sw height:sh mipmapped:NO];
                td.storageMode = MTLStorageModePrivate; td.usage = MTLTextureUsageRenderTarget;
                st = [g_dev newTextureWithDescriptor:td];
                if (!st) { RED_ONCE(72, "Downsample staging texture allocation failed: %lux%lu format %lu", (unsigned long)sw, (unsigned long)sh, (unsigned long)s.pixelFormat); return nil; }
                res_add(st);
                if (stage_n < 4) stage[stage_n++] = st;
                else { defer_obj_release(stage[0]); for (int i = 0; i < 3; i++) stage[i] = stage[i + 1]; stage[3] = st; }
            }
            rdst = st; rdl = 0; rdz = 0;
        }
        rp_end(); enc_close_blit();
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        MTLPixelFormat pf = s.pixelFormat;
        int depth = pf == MTLPixelFormatDepth32Float || pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float_Stencil8;
        MTLRenderPassAttachmentDescriptor *a = depth ? rp.depthAttachment : rp.colorAttachments[0];
        a.texture = s; a.level = sl; a.slice = sz0; a.resolveTexture = rdst; a.resolveLevel = rdl; a.resolveSlice = rdz;
        a.loadAction = MTLLoadActionLoad; a.storeAction = MTLStoreActionStoreAndMultisampleResolve;
        if (depth) rp.depthAttachment.depthResolveFilter = MTLMultisampleDepthResolveFilterSample0;
        enc_r_end(enc_r_begin(rp));
        if (rdst != d) {
            enc_b_copy_texture(blit(), rdst, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(MIN(sw, dw), MIN(sh, dh), 1), d, dz0, dl, MTLOriginMake(0, 0, 0));
            static int once; if (!once++) MLOG("multisample downsample with different sizes: %lux%lu %lu samples format %lu → %lux%lu (copied %lux%lu corner)",
                                               (unsigned long)sw, (unsigned long)sh, (unsigned long)s.sampleCount, (unsigned long)s.pixelFormat,
                                               (unsigned long)dw, (unsigned long)dh, (unsigned long)MIN(sw, dw), (unsigned long)MIN(sh, dh));
        }
        return d_base;
    }
    PD("t src=%llu lv%u sl%u xyz=%d,%d,%d dst=%llu lv%u sl%u xyz=%d,%d,%d size=%d,%d,%d", c->src->serial, sl, sz0, c->sr.xoffset, c->sr.yoffset, c->sr.zoffset,
       c->dst->serial, dl, dz0, c->dr.xoffset, c->dr.yoffset, c->dr.zoffset, c->sr.width, c->sr.height, c->sr.depth);
    int s3 = c->src->d.target == 2, d3 = c->dst->d.target == 2, nz = c->sr.depth ? c->sr.depth : 1;
    // The draw path renders into the destination: one made without render-target use (packaged) gets it first, as a whole-level clear does (Paper Mario: The Thousand-Year Door copies a
    // 128x128 RGBA8 render target into an RG8 texture, mirrored in Y)
    if ((c->sr.width != c->dr.width || c->sr.height != c->dr.height || s.pixelFormat != d.pixelFormat || (c->flags & (NVN_COPY_FLAGS_MIRROR_X_BIT | NVN_COPY_FLAGS_MIRROR_Y_BIT))) && !s3 && !d3
        && !(d_base.usage & MTLTextureUsageRenderTarget) && !mtl_fmt_block(d_base.pixelFormat) && d_base.sampleCount == 1 && !fmt_int_or_ds(s.pixelFormat) && !fmt_int_or_ds(d.pixelFormat)) {
        d_base = tex_upgrade(c->dst, d_base, MTLTextureUsageRenderTarget, d_base.pixelFormat);
        d = copy_t2t_view_fmt(c->dst, &d_base, &c->dv, c->has_dv);
        if (same_tex) { s_base = d_base; s = copy_t2t_view_fmt(c->src, &s_base, &c->sv, c->has_sv); }
    }
    if ((c->sr.width != c->dr.width || c->sr.height != c->dr.height || s.pixelFormat != d.pixelFormat || (c->flags & (NVN_COPY_FLAGS_MIRROR_X_BIT | NVN_COPY_FLAGS_MIRROR_Y_BIT))) && !s3 && !d3
        && (c->sr.depth ? c->sr.depth : 1) == (c->dr.depth ? c->dr.depth : 1)
        && !(c->flags & ~(NVN_COPY_FLAGS_ENGINE_2D_BIT | NVN_COPY_FLAGS_LINEAR_FILTER_BIT | NVN_COPY_FLAGS_MIRROR_X_BIT | NVN_COPY_FLAGS_MIRROR_Y_BIT))
        && copy_t2t_draw(s, d, sl, sz0, dl, dz0, &c->sr, &c->dr, !!(c->flags & NVN_COPY_FLAGS_LINEAR_FILTER_BIT), c->flags))   // format change / scaling / mirroring: draw it (see copy_t2t_draw)
        return d_base;
    // The depth plane of a depth-stencil texture into a depth-only one, or back (EA SPORTS FC 27's Frostbite copies its 1920x1080 Depth32Float_Stencil8 target into a Depth32Float
    // texture): a blit copies only between equal formats, so the 32-bit float depth goes through a buffer, taken from and written to the combined texture's depth plane
    if (!s3 && !d3 && c->sr.width == c->dr.width && c->sr.height == c->dr.height && (c->sr.depth ? c->sr.depth : 1) == 1 && (c->dr.depth ? c->dr.depth : 1) == 1
        && !(c->flags & ~NVN_COPY_FLAGS_ENGINE_2D_BIT & ~NVN_COPY_FLAGS_LINEAR_FILTER_BIT) && s.sampleCount == 1 && d.sampleCount == 1
        && ((s.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 && d.pixelFormat == MTLPixelFormatDepth32Float) || (s.pixelFormat == MTLPixelFormatDepth32Float && d.pixelFormat == MTLPixelFormatDepth32Float_Stencil8))) {
        static id<MTLBuffer> plane;   // kept from copy to copy, replaced (deferred) by a larger one
        NSUInteger row = (NSUInteger)c->sr.width * 4, img = row * (NSUInteger)c->sr.height;
        if (!plane || plane.length < img) {
            if (plane) defer_obj_release(plane);
            plane = [g_dev newBufferWithLength:img options:MTLResourceStorageModePrivate];
            if (!plane) { RED_ONCE(132, "depth plane copy: cannot create a %#lx-byte staging buffer", (unsigned long)img); return nil; }
            res_add(plane);
        }
        MTLBlitOption so = s.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone, dop = d.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone;
        enc_b_copy_texture_buffer_opt(blit(), s, sz0, sl, MTLOriginMake(c->sr.xoffset, c->sr.yoffset, 0), MTLSizeMake(c->sr.width, c->sr.height, 1), plane, 0, row, img, so);
        enc_b_copy_buffer_texture_opt(blit(), plane, 0, row, img, MTLSizeMake(c->sr.width, c->sr.height, 1), d, dz0, dl, MTLOriginMake(c->dr.xoffset, c->dr.yoffset, 0), dop);
        static int once; if (!once++) MLOG("depth plane copy: %dx%d Metal format %lu → %lu through a staging buffer", c->sr.width, c->sr.height, (unsigned long)s.pixelFormat, (unsigned long)d.pixelFormat);
        return d_base;
    }
    // Equal-size bit-preserving copy between distinct formats of the same texel size (e.g. Star Wars Outlaws copies 64x64 R16Uint → R16Unorm without ENGINE_2D):
    // reinterpret the source via a pixel-format view so the GPU blit copies raw texel bits directly.
    if (c->sr.width == c->dr.width && c->sr.height == c->dr.height && (c->sr.depth ? c->sr.depth : 1) == (c->dr.depth ? c->dr.depth : 1)
        && !(c->flags & ~NVN_COPY_FLAGS_ENGINE_2D_BIT & ~NVN_COPY_FLAGS_LINEAR_FILTER_BIT) && s.pixelFormat != d.pixelFormat
        && s.sampleCount == d.sampleCount && !mtl_fmt_block(s.pixelFormat) && !mtl_fmt_block(d.pixelFormat)
        && mtl_pf_bytes(s.pixelFormat) && mtl_pf_bytes(s.pixelFormat) == mtl_pf_bytes(d.pixelFormat)) {
        if (tex_need_pfv(s_base.pixelFormat, d.pixelFormat) && !(s_base.usage & MTLTextureUsagePixelFormatView)) {
            s_base = tex_upgrade_pfv(c->src, s_base, d.pixelFormat);
            if (same_tex) { d_base = s_base; d = copy_t2t_view_fmt(c->dst, &d_base, &c->dv, c->has_dv); }
        }
        id<MTLTexture> sv = (!tex_need_pfv(s_base.pixelFormat, d.pixelFormat) || (s_base.usage & MTLTextureUsagePixelFormatView)) ? [s_base newTextureViewWithPixelFormat:d.pixelFormat] : nil;
        if (sv) { s = sv; defer_obj_unref(sv); }
    }
    if (c->sr.width != c->dr.width || c->sr.height != c->dr.height || (c->sr.depth ? c->sr.depth : 1) != (c->dr.depth ? c->dr.depth : 1) || (c->flags & ~NVN_COPY_FLAGS_ENGINE_2D_BIT & ~NVN_COPY_FLAGS_LINEAR_FILTER_BIT)
        || s.pixelFormat != d.pixelFormat) {
        RED_ONCE(33, "texture→texture copy case not implemented: %dx%dx%d→%dx%dx%d flags %#x format %lu→%lu 3D %d→%d", c->sr.width, c->sr.height, c->sr.depth, c->dr.width, c->dr.height, c->dr.depth,
                 c->flags, (unsigned long)s.pixelFormat, (unsigned long)d.pixelFormat, s3, d3);
        return nil;
    }
    id<MTL4ComputeCommandEncoder> b = blit();
    if (s3 && d3)
        enc_b_copy_texture(b, s, 0, sl, MTLOriginMake(c->sr.xoffset, c->sr.yoffset, c->sr.zoffset), MTLSizeMake(c->sr.width, c->sr.height, nz), d, 0, dl, MTLOriginMake(c->dr.xoffset, c->dr.yoffset, c->dr.zoffset));
    else
        for (int z = 0; z < nz; z++) {
            // WRC Generations copies a 2D texture into a volume. Metal addresses a
            // volume plane through origin.z, and an array layer through the slice.
            unsigned src_z = c->sr.zoffset + z, dst_z = c->dr.zoffset + z;
            enc_b_copy_texture(b, s, s3 ? 0 : sz0 + src_z, sl, MTLOriginMake(c->sr.xoffset, c->sr.yoffset, s3 ? src_z : 0),
                               MTLSizeMake(c->sr.width, c->sr.height, 1), d, d3 ? 0 : dz0 + dst_z, dl, MTLOriginMake(c->dr.xoffset, c->dr.yoffset, d3 ? dst_z : 0));
        }
    return d_base;
}
// The destination's written region reaches its storage too when the CPU can read it (gsb_store), after the copy in command order: a 3D destination's planes from the region's z, any
// other's layers from the view's first
static void copy_t2t(const p_copy_t2t *c) {
    if (g_nbcp && !g_enc) bcp_flush();
    id<MTLTexture> d = copy_t2t_enc(c);
    if (!d) return;
    unsigned level = c->has_dv && c->dv.set_levels ? c->dv.base_level : 0;
    unsigned first = (c->dst->d.target != NVN_TEXTURE_TARGET_3D && c->has_dv && c->dv.set_layers ? c->dv.min_layer : 0) + (unsigned)c->dr.zoffset;
    fam_mark_valid(d);
    bcp_after(c->dst, level, first, &c->dr);
    if (!level) ua_note_write(c->dst, d, 0, 0);
    fb_snap_invalidate(c->dst->serial);
    gsb_store(c->dst, d, level, first, (unsigned)(c->dr.depth ? c->dr.depth : 1), &c->dr);
}

// NVN2's DLSS on MetalFX's temporal scaler, one scaler per network and set of formats and texture sizes (hle_nvn.c "NVN2's DLSS"). The flags are NGX's feature flags (the game passes 0x2000000a: motion
// vectors at the input's size, inverted depth, with 0x40 for its DLSSAutoExposure). Where MetalFX takes no scaler for the formats, or a depth or motion texture is missing, the input is scaled
// bilinearly into the output with a red line: the frame stays whole, without the temporal gain
enum { DLSS_F_MV_LOWRES = 1 << 1, DLSS_F_DEPTH_INVERTED = 1 << 3, DLSS_F_AUTO_EXPOSURE = 1 << 6 };
// The networks are named by their serials (hle_nvn.c nvnDlssNetworkInitialize), so one made again in the same memory is another network here. A scaler retired on
// nvnDlssNetworkFinalize (mtl_dlss_forget) or evicted when the cache is full (Fast Fusion had made 8 networks by its 9th minute) is held until this submission completes
// (defer_obj_release): a Metal 4 command buffer does not retain what is encoded into it, and the network's earlier evaluations in the submission still use it. Dropped at once, the
// commit crashed in -[_MTL4MachineLearningCommandEncoder encodeToCommandQueue:] ("-[AGXG17XFamilyMLContext executable]: unrecognized selector"). When all slots are full, a new
// entry takes the slot used least recently: slot 0 was always taken, which could be the network the game was drawing with.
// A scaler is keyed by the textures' sizes, not by the input's: NVN2 reports a range of inputs (hle_nvn.c nvnDlssNetworkBuilderGetOptimalSettings), and a game with a dynamic resolution
// renders a new size into the same textures as often as each frame. MetalFX's input content properties take that: the scaler's input is the textures' common size, its content scale
// runs from that size's (the content filling them; no less than the device's least) up to the most the device takes, and each evaluation sets its own content size. Keyed by the input's size, every new size made
// a scaler again (a Metal compile) and lost the history. An input smaller than the device supports uses the bilinear draw for that frame and leaves the scaler cache intact.
// DLSS's bias-current-colour mask is MetalFX's reactive mask: both run from 0 (the network's own history) to 1 (the current colour alone, history ignored), in the input's
// pixels, so the scaler is made for the mask's format and takes its texture and corner (Star Fox: R8, 0 or 1, over a band at the top and bottom of its cinematics). A mask
// format MetalFX makes no scaler for is dropped with a red line and the scaler made without it (mask 0 everywhere), rather than losing the scaler to the bilinear stand-in
// MetalFX's temporal scaler writes alpha 1 even when its RGBA input has another alpha. NVN2 DLSS preserves all four colour channels: after MetalFX has produced RGB,
// draw the input alpha over its output with an alpha-only write mask. The pipeline and argument table are host objects used only inside rec_cb_block, on the real command buffer.
static id<MTL4ArgumentTable> g_dlss_alpha_at, g_dlss_q_alpha_at;
static id<MTLSamplerState> g_dlss_alpha_samp;
static id<MTLRenderPipelineState> dlss_alpha_pso(MTLPixelFormat pf) {
    static NSMutableDictionary<NSNumber *, id<MTLRenderPipelineState>> *cache; static id<MTLFunction> vf, ff; static int failed;
    if (failed) return nil;
    if (!cache) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("copy", &e);
        vf = [lib newFunctionWithName:@"vs"]; ff = [lib newFunctionWithName:@"fsa"];
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxTextureBindCount = 1; ad.maxSamplerStateBindCount = 1; ad.maxBufferBindCount = 1;
        g_dlss_alpha_at = [g_dev newArgumentTableWithDescriptor:ad error:&e];
        g_dlss_q_alpha_at = [g_dev newArgumentTableWithDescriptor:ad error:&e];
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new]; sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear;
        sd.sAddressMode = sd.tAddressMode = MTLSamplerAddressModeClampToEdge; sd.supportArgumentBuffers = YES;
        g_dlss_alpha_samp = [g_dev newSamplerStateWithDescriptor:sd];
        if (!vf || !ff || !g_dlss_alpha_at || !g_dlss_q_alpha_at || !g_dlss_alpha_samp) {
            failed = 1; MLOG("[RED] DLSS: cannot create the alpha-preserving pass: %s; scaling bilinearly", e.localizedDescription.UTF8String); return nil;
        }
        cache = [NSMutableDictionary dictionary];
    }
    NSNumber *key = @(pf); id<MTLRenderPipelineState> ps = cache[key];
    if (!ps) {
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new]; pd.vertexFunction = vf; pd.fragmentFunction = ff;
        pd.colorAttachments[0].pixelFormat = pf; pd.colorAttachments[0].writeMask = MTLColorWriteMaskAlpha;
        NSError *e = nil; ps = dev_rps(pd, &e);
        if (!ps) { MLOG("[RED] DLSS: cannot create the alpha-only pipeline for output format %lu: %s; scaling bilinearly", (unsigned long)pf, e.localizedDescription.UTF8String); return nil; }
        cache[key] = ps;
    }
    return ps;
}

// One scaler per network and input box, not one per network: a game with dynamic resolution renders into textures of a few sizes and steps between them every few
// seconds, and each synchronous build stalls the replay about 80 ms (Xenoblade Chronicles DE, 0400FF500E34A001: 1280x720 to 960x540, 191 builds and 190 frames of
// about 88 ms in 5 minutes of play). A kept scaler that becomes the network's current one again starts with a reset, as a new one does: its history is from another size.
// Finalized networks (mtl_dlss_forget) drop all their cached scalers via deferred release on the replay thread so dead networks do not pin GPU memory across slots.
typedef struct {
    uint64_t net, used;
    id<MTL4FXTemporalScaler> sc;
    id<MTLTexture> inputs[DLSS_TEXTURES];
    id<MTLTexture> mv_in;       // pre-27 fallback: output-size motion vectors drawn down to the input's size (dlss_motion_to_input)
    id<MTLTexture> out_stage;   // pre-27 fallback: ow x oh output texture blitted into a larger or offset output texture
    NSUInteger key[11];
    float lo, hi;
    int fresh, mask, cur, staged, out_mv;
} dlss_scaler;
#define DLSS_KEEP 12
static dlss_scaler g_dlss[DLSS_KEEP];
static uint64_t g_dlss_use;
static id<MTL4Compiler> g_dlss_comp;
static int g_dlss_no_native_out_mv;   // test hook for t_dlss_mfx.m to exercise the pre-27 downscale fallback on macOS 27+
static int g_dlss_no_native_subout;   // test hook for t_dlss_mfx.m to exercise the pre-27 staged-output fallback on macOS 27+
static void dlss_scaler_drop(dlss_scaler *e) {
    if (e->sc) defer_obj_release(e->sc);
    e->sc = nil;
    for (int k = 0; k < DLSS_TEXTURES; k++) {
        if (e->inputs[k]) defer_obj_release(e->inputs[k]);
        e->inputs[k] = nil;
    }
    if (e->mv_in) defer_obj_release(e->mv_in);
    e->mv_in = nil;
    if (e->out_stage) defer_obj_release(e->out_stage);
    e->out_stage = nil;
    e->staged = e->out_mv = 0;
}
static pthread_mutex_t g_dlss_retire_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t *g_dlss_retire;
static size_t g_dlss_retire_n, g_dlss_retire_cap;
static _Atomic size_t g_dlss_retire_pending;
void mtl_dlss_forget(uint64_t serial) {
    if (!serial) return;
    pthread_mutex_lock(&g_dlss_retire_mu);
    if (g_dlss_retire_n == g_dlss_retire_cap) {
        size_t ncap = g_dlss_retire_cap ? g_dlss_retire_cap * 2 : 16;
        uint64_t *p = realloc(g_dlss_retire, ncap * sizeof *p);
        if (!p) { pthread_mutex_unlock(&g_dlss_retire_mu); return; }
        g_dlss_retire = p; g_dlss_retire_cap = ncap;
    }
    g_dlss_retire[g_dlss_retire_n++] = serial;
    atomic_store_explicit(&g_dlss_retire_pending, g_dlss_retire_n, memory_order_release);
    pthread_mutex_unlock(&g_dlss_retire_mu);
}
void dlss_retire_drain(void) {
    if (!atomic_load_explicit(&g_dlss_retire_pending, memory_order_acquire)) return;
    for (;;) {
        uint64_t batch[16]; size_t n = 0;
        pthread_mutex_lock(&g_dlss_retire_mu);
        n = g_dlss_retire_n < 16 ? g_dlss_retire_n : 16;
        if (n) {
            memcpy(batch, g_dlss_retire, n * sizeof *batch);
            g_dlss_retire_n -= n;
            if (g_dlss_retire_n) memmove(g_dlss_retire, g_dlss_retire + n, g_dlss_retire_n * sizeof *batch);
        }
        atomic_store_explicit(&g_dlss_retire_pending, g_dlss_retire_n, memory_order_release);
        pthread_mutex_unlock(&g_dlss_retire_mu);
        if (!n) break;
        for (size_t k = 0; k < n; k++) for (int i = 0; i < DLSS_KEEP; i++) {
            if (g_dlss[i].net != batch[k]) continue;
            dlss_scaler_drop(&g_dlss[i]);
            g_dlss[i].net = 0; g_dlss[i].used = 0; g_dlss[i].lo = g_dlss[i].hi = 0; g_dlss[i].fresh = g_dlss[i].mask = g_dlss[i].cur = 0;
            memset(g_dlss[i].key, 0, sizeof g_dlss[i].key);
        }
    }
}
// Without NGX's MVLowRes flag (1 << 1), DLSS takes motion vectors at the output's size in output pixels (NVIDIA's dilated high-resolution vectors, the default of Unreal's DLSS
// plugin: r.NGX.DLSS.DilateMotionVectors 1). A map that does not cover the output (e.g. an input-size map without the flag) stays on the input-size path.
static int dlss_motion_is_output_res(const p_dlss *c, id<MTLTexture> mot, NSUInteger iw, NSUInteger ih, NSUInteger ow, NSUInteger oh) {
    int mx = c->base[DLSS_MOTION][0], my = c->base[DLSS_MOTION][1];
    return !(c->flags & DLSS_F_MV_LOWRES) && mx >= 0 && my >= 0 && (ow > iw || oh > ih) &&
           mot.width >= (NSUInteger)mx + ow && mot.height >= (NSUInteger)my + oh;
}
static int dlss_can_stage(const p_dlss *c, id<MTLTexture> col, id<MTLTexture> dep, id<MTLTexture> mot, id<MTLTexture> bias,
                          NSUInteger iw, NSUInteger ih, NSUInteger w, NSUInteger h, int out_mv) {
    if (iw > w || ih > h) return 0;
    const id<MTLTexture> inputs[] = {col, dep, mot, nil, bias};
    for (int k = DLSS_COLOR; k <= DLSS_BIAS; k++) {
        id<MTLTexture> t = inputs[k];
        if (!t || (k == DLSS_MOTION && out_mv)) continue;
        int x = c->base[k][0], y = c->base[k][1];
        if (t.textureType != MTLTextureType2D || t.sampleCount != 1 || mtl_fmt_block(t.pixelFormat) || x < 0 || y < 0 ||
            (NSUInteger)x + iw > t.width || (NSUInteger)y + ih > t.height) return 0;
    }
    return 1;
}
// Active DLSS output extent inside out: NVN2 defines the output subrectangle size by the network's output resolution (SetOutputResolution / NetworkResize), not the backing
// texture's dimensions (Elden Ring handheld evaluates a 1536x864 network into 1920x1080 textures). Falls back to out's full dimensions when unset or out of bounds.
static void dlss_output_size(const p_dlss *c, id<MTLTexture> out, NSUInteger *ow_out, NSUInteger *oh_out) {
    int dx = c->base[DLSS_OUTPUT][0], dy = c->base[DLSS_OUTPUT][1];
    NSUInteger ow = out.width, oh = out.height;
    if (c->ow > 0 && c->oh > 0) {
        if (dx >= 0 && dy >= 0 && (NSUInteger)dx + (NSUInteger)c->ow <= out.width && (NSUInteger)dy + (NSUInteger)c->oh <= out.height) {
            ow = (NSUInteger)c->ow; oh = (NSUInteger)c->oh;
        } else {
            static int once;
            if (!once++) MLOG("[RED] DLSS: output %dx%d at %d,%d exceeds %lux%lu output texture; using texture size",
                              c->ow, c->oh, dx, dy, (unsigned long)out.width, (unsigned long)out.height);
        }
    }
    *ow_out = ow; *oh_out = oh;
}
static dlss_scaler *dlss_scaler_for(const p_dlss *c, id<MTLTexture> col, id<MTLTexture> dep, id<MTLTexture> mot, id<MTLTexture> out, id<MTLTexture> bias, NSUInteger iw, NSUInteger ih) {
    dlss_retire_drain();
    NSUInteger ow, oh; dlss_output_size(c, out, &ow, &oh);
    const int out_mv = dlss_motion_is_output_res(c, mot, iw, ih, ow, oh);
    int native_out_mv = 0;
    if (out_mv && !g_dlss_no_native_out_mv) {
        if (@available(macOS 27.0, iOS 27.0, *)) native_out_mv = 1;
    }
    int native_subout = 0;
    if (!g_dlss_no_native_subout) {
        if (@available(macOS 27.0, iOS 27.0, *)) native_subout = 1;
    }
    NSUInteger bw = MIN(col.width, dep.width), bh = MIN(col.height, dep.height);   // the input box every input-res texture holds
    if (!out_mv) { bw = MIN(bw, mot.width); bh = MIN(bh, mot.height); }
    if (bias) { bw = MIN(bw, bias.width); bh = MIN(bh, bias.height); }
    NSUInteger key[11] = {col.pixelFormat, dep.pixelFormat, mot.pixelFormat, out.pixelFormat, bias ? bias.pixelFormat : 0, bw, bh, ow, oh, c->flags, (NSUInteger)native_out_mv};
    float s_lo = MIN((float)ow / (float)iw, (float)oh / (float)ih), s_hi = MAX((float)ow / (float)iw, (float)oh / (float)ih);   // this evaluation's scale
    dlss_scaler *prev = NULL;
    for (int i = 0; i < DLSS_KEEP; i++)
        if (g_dlss[i].net == c->net && g_dlss[i].net && g_dlss[i].cur) { prev = &g_dlss[i]; break; }
    static float min_scale, max_scale;
    if (min_scale <= 0) min_scale = [MTLFXTemporalScalerDescriptor supportedInputContentMinScaleForDevice:g_dev];
    if (max_scale <= 0) max_scale = [MTLFXTemporalScalerDescriptor supportedInputContentMaxScaleForDevice:g_dev];
    if ((min_scale > 0 && s_lo < min_scale) || (max_scale > 0 && s_hi > max_scale)) {
        // A descriptor beyond MetalFX's limit fails even when the textures can hold a supported size next frame.
        if (prev) prev->fresh = 1;
        static int once;
        if (!once++) MLOG("[RED] DLSS: input %lux%lu → %lux%lu needs %.2f-%.2fx, outside MetalFX's %.2f-%.2fx range; scaling that frame bilinearly",
                          (unsigned long)iw, (unsigned long)ih, (unsigned long)ow, (unsigned long)oh, s_lo, s_hi, min_scale, max_scale);
        return NULL;
    }
    // Resolve the final descriptor before looking it up. A network changing
    // only its backing can reuse the history in its output-sized scaler.
    // On pre-27 MetalFX, also stage inputs when their backing exceeds the output extent (inputWidth <= outputWidth).
    const int same_output = prev && !memcmp(prev->key, key, 5 * sizeof(*key)) &&
        prev->key[7] == key[7] && prev->key[8] == key[8] && prev->key[9] == key[9] && prev->key[10] == key[10];
    const int need_stage_in = (!native_subout && (bw > ow || bh > oh)) ||
        (same_output && (prev->staged || prev->key[5] != bw || prev->key[6] != bh));
    const int staged = need_stage_in && dlss_can_stage(c, col, dep, mot, bias, iw, ih, ow, oh, out_mv);
    if (staged) { key[5] = bw = ow; key[6] = bh = oh; }
    dlss_scaler *e = NULL, *spare = NULL;
    for (int i = 0; i < DLSS_KEEP; i++) {
        dlss_scaler *s = &g_dlss[i];
        if (s->net == c->net && s->net && !memcmp(s->key, key, sizeof key)) { e = s; break; }
        if (!spare || (spare->net && (!s->net || s->used < spare->used))) spare = s;
    }
    if (!e) { e = spare; if (e == prev) prev = NULL; e->net = c->net; dlss_scaler_drop(e); memset(e->key, 0, sizeof e->key); e->cur = 0; }
    if (e != prev) { if (prev) prev->cur = 0; e->cur = 1; e->fresh = 1; }   // back to a kept scaler: its history is another size's
    e->used = ++g_dlss_use;
    if (!memcmp(e->key, key, sizeof key) && (!e->sc || (s_lo >= e->lo && s_hi <= e->hi))) {
        // Staging changes how the input reaches the scaler. Its descriptor
        // and history still apply when the staging textures match the old size.
        e->staged = staged;
        return e->sc ? e : NULL;
    }
    memcpy(e->key, key, sizeof key); dlss_scaler_drop(e); e->fresh = 1; e->staged = staged; e->out_mv = native_out_mv;
    NSError *err = nil;
    if (!g_dlss_comp) g_dlss_comp = [g_dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&err];
    e->lo = MIN(s_lo, MAX(MIN((float)ow / (float)bw, (float)oh / (float)bh), min_scale));
    e->hi = max_scale > 0 ? max_scale : s_hi;
    MTLFXTemporalScalerDescriptor *d = [MTLFXTemporalScalerDescriptor new];
    d.colorTextureFormat = col.pixelFormat; d.depthTextureFormat = dep.pixelFormat; d.motionTextureFormat = mot.pixelFormat; d.outputTextureFormat = out.pixelFormat;
    d.inputWidth = bw; d.inputHeight = bh; d.outputWidth = ow; d.outputHeight = oh;
    d.autoExposureEnabled = (c->flags & DLSS_F_AUTO_EXPOSURE) != 0;
    if (@available(macOS 27.0, iOS 27.0, *)) {
        if (native_out_mv) d.outputResolutionMotionVectorsEnabled = YES;
    }
    // Build the final upscaler now, not in the background. With the default (NO), MetalFX hands back an interim upscaler and swaps in the one it compiles behind it; on
    // Xenoblade Chronicles: Definitive Edition – Nintendo Switch 2 Edition (0400FF500E34A001, 2.0.0; M2 Pro, macOS 27.3 26C5035r) that swap failed every run on the 97th
    // evaluation of the fourth scaler the game's dynamic resolution made in its first second: MPSGraph's ANE region asserted `ANE inference operation failed`
    // (Code=-19, inferenceCount 96) and aborted; with MTL_ERROR_MODE=nslog the GPU command buffer waiting on that inference timed out instead and macOS revoked GPU
    // access. Built synchronously, the same boot ran 2,697 evaluations to its time limit, and the frames that make the scalers took no longer
    d.requiresSynchronousInitialization = YES;
    d.inputContentPropertiesEnabled = YES; d.inputContentMinScale = e->lo; d.inputContentMaxScale = e->hi;
    const int fx = g_dlss_comp && [MTLFXTemporalScalerDescriptor supportsMetal4FX:g_dev];
    e->mask = bias != nil;
    if (bias) { d.reactiveMaskTextureEnabled = YES; d.reactiveMaskTextureFormat = bias.pixelFormat; }
    e->sc = fx ? [d newTemporalScalerWithDevice:g_dev compiler:g_dlss_comp] : nil;
    if (fx && !e->sc && bias) {
        MLOG("[RED] DLSS: MetalFX makes no temporal scaler with a reactive mask of format %lu; the game's bias mask is dropped", (unsigned long)bias.pixelFormat);
        d.reactiveMaskTextureEnabled = NO; e->mask = 0;
        e->sc = [d newTemporalScalerWithDevice:g_dev compiler:g_dlss_comp];
    }
    if (fx && !e->sc && native_out_mv) {
        MLOG("DLSS: MetalFX made no temporal scaler with output-size motion vectors; drawing them down to the input's size");
        if (@available(macOS 27.0, iOS 27.0, *)) d.outputResolutionMotionVectorsEnabled = NO;
        e->out_mv = 0;
        e->sc = [d newTemporalScalerWithDevice:g_dev compiler:g_dlss_comp];
    }
    char out_sub[48] = "";
    if (ow != out.width || oh != out.height) snprintf(out_sub, sizeof out_sub, " (in %lux%lu)", (unsigned long)out.width, (unsigned long)out.height);
    if (!e->sc) MLOG("[RED] DLSS: MetalFX makes no temporal scaler for colour format %lu, depth %lu, motion %lu, output %lu, %lux%lu (scale %.2f-%.2f) → %lux%lu%s; scaling bilinearly", (unsigned long)col.pixelFormat,
                     (unsigned long)dep.pixelFormat, (unsigned long)mot.pixelFormat, (unsigned long)out.pixelFormat, (unsigned long)bw, (unsigned long)bh, e->lo, e->hi, (unsigned long)ow, (unsigned long)oh, out_sub);
    else MLOG("DLSS: MetalFX temporal scaler %lux%lu (scale %.2f-%.2f, first content %lux%lu) → %lux%lu%s, colour format %lu, depth %lu, motion %lu%s, output %lu, reactive mask %lu", (unsigned long)bw, (unsigned long)bh, e->lo, e->hi,
              (unsigned long)iw, (unsigned long)ih, (unsigned long)ow, (unsigned long)oh, out_sub, (unsigned long)col.pixelFormat, (unsigned long)dep.pixelFormat, (unsigned long)mot.pixelFormat,
              e->out_mv ? " (output-size)" : "", (unsigned long)out.pixelFormat, e->mask ? (unsigned long)bias.pixelFormat : 0ul);
    return e->sc ? e : NULL;
}
static int dlss_stage_inputs(dlss_scaler *e, p_dlss *a, __strong id<MTLTexture> *src, NSUInteger iw, NSUInteger ih) {
    id<MTL4FXTemporalScaler> sc = e->sc;
    MTLTextureUsage mask_usage = 0;
    if (e->mask) {
        if (@available(macOS 27.0, iOS 27.0, *)) mask_usage = sc.reactiveMaskTextureUsage;
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        else mask_usage = sc.reactiveTextureUsage;
#pragma clang diagnostic pop
    }
    const MTLTextureUsage usage[] = {
        sc.colorTextureUsage | MTLTextureUsageShaderRead, sc.depthTextureUsage, sc.motionTextureUsage, 0, mask_usage,
    };
    for (int k = DLSS_COLOR; k <= DLSS_BIAS; k++) {
        id<MTLTexture> t = src[k];
        if (!t || (k == DLSS_BIAS && !e->mask) || (k == DLSS_MOTION && e->out_mv) || e->inputs[k] ||
            (t.width == sc.inputWidth && t.height == sc.inputHeight)) continue;
        MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:t.pixelFormat
            width:sc.inputWidth height:sc.inputHeight mipmapped:NO];
        desc.storageMode = MTLStorageModePrivate;
        desc.usage = usage[k];
        e->inputs[k] = [g_dev newTextureWithDescriptor:desc];
        if (!e->inputs[k]) return 0;
        res_add(e->inputs[k]);
    }
    for (int k = DLSS_COLOR; k <= DLSS_BIAS; k++) {
        id<MTLTexture> t = src[k];
        if (!t || (k == DLSS_BIAS && !e->mask) || (k == DLSS_MOTION && e->out_mv) || (t.width == sc.inputWidth && t.height == sc.inputHeight)) continue;
        enc_b_copy_texture(blit(), t, 0, 0, MTLOriginMake((NSUInteger)a->base[k][0], (NSUInteger)a->base[k][1], 0),
            MTLSizeMake(iw, ih, 1), e->inputs[k], 0, 0, MTLOriginMake(0, 0, 0));
        src[k] = e->inputs[k];
        a->base[k][0] = a->base[k][1] = 0;
    }
    return 1;
}
// MetalFX's Metal 4 scalers open encoders of their own with no barrier, before or after their work. Before them, in cb: an encoder that waits for the queue's earlier work and
// holds the queue's later work (the scaler's encoders) behind its own, a copy: from src's region at o into dst at the origin when the caller copies (the present's crop), else
// one word of a scratch buffer. Barriers around no work order nothing (An encoder of barriers alone orders nothing, docs/reference/rendering.md): behind an empty encoder of
// them a reader read what a slow pass just before was still writing, in most rounds, and behind the word none did. On the replay's command buffer the next draw pass then takes its
// consumer barrier, which is what orders it after the scaler (a pass after a relaxed end skips it, enc_r_begin_pass: the first draw pass after DLSS read its output early in every
// round with DM_NVN_BARRIER=game, t_dlss_mfx)
static id<MTLBuffer> mfx_order_words(void) {
    static id<MTLBuffer> words; static dispatch_once_t once;
    dispatch_once(&once, ^{ words = [g_dev newBufferWithLength:32 options:MTLResourceStorageModePrivate]; words.label = @"MetalFX order words"; res_add(words); res_commit(); });
    return words;
}
static void mfx_order(id<MTL4CommandBuffer> cb, id<MTLTexture> src, MTLOrigin o, MTLSize z, id<MTLTexture> dst) {
    id<MTLBuffer> words = mfx_order_words();
    // The presents' command buffers (on g_pq4 with DM_PRESENT_QUEUE) use the second half. The first half's other writers (g_q4's MetalFX work, the temporal MetalFX queue
    // of dlss_queue_encode, present_offscreen_m4 on g_q4) can overlap; each copies the same unchanged word, as nothing writes the word a copy reads
    NSUInteger at = 0; for (int i = 0; i < 3; i++) if (cb == g_present_cb[i]) at = 16;
    if (cb == g_cb && g_tf_enc) tf_pass_end();   // no other encoder may be open on the replay's command buffer
    id<MTL4ComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit visibilityOptions:resource_vis()];
    if (dst) { fbd_written(dst); col_cc_inv(dst); }
    if (dst) [ce copyFromTexture:src sourceSlice:0 sourceLevel:0 sourceOrigin:o sourceSize:z toTexture:dst destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    else [ce copyFromBuffer:words sourceOffset:at toBuffer:words destinationOffset:at + 8 size:4];
    [ce barrierAfterStages:MTLStageBlit beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
    [ce endEncoding];
    if (cb == g_cb) g_last_end_relaxed = 0;
}
// MetalFX's internal work can sit idle for tens of milliseconds on the main
// graphics queue even when its command buffer is already committed. Use a
// dedicated queue for this work and order both edges on the GPU. Splitting the
// main command buffer alone did not remove the idle interval.
// MetalFX V4's [queue commit:] synchronously invokes MPSGraph / ANE submission (~1.1-1.6 ms on Apple Silicon).
// Running encode + commit on a dedicated serial dispatch queue with a per-slot local residency set (only the <=9
// allocations MetalFX touches, not g_res) keeps dm-encode free to encode post-DLSS passes immediately and drops
// g_res_commit_mu contention with the display link and residency commits.
static dispatch_queue_t g_dlss_submit_q;
static void dlss_queue_drain(void) {
    dispatch_queue_t q = g_dlss_submit_q;
    if (q) dispatch_sync(q, ^{});
}
static int dlss_queue_encode(void (^encode)(id<MTL4CommandBuffer>, id<MTL4ArgumentTable>), __unsafe_unretained id<MTLAllocation> const *res, int nres) {
    static int mode = -1;
    if (mode < 0) {
        int available = 0;
#if TARGET_OS_OSX
        if (@available(macOS 27.0, *)) available = 1;
#endif
        mode = sw_mode("DM_NVN_DLSS_QUEUE", available);
    }
    if (!sw_on(mode) || !g_cb || g_enc || g_rp.rt_merged) return 0;
    static id<MTL4CommandQueue> queue;
    static id<MTLSharedEvent> event;
    static MTLSharedEventListener *listener;
    static uint64_t value;
    static int tried;
    if (!tried) {
        tried = 1;
        MTL4CommandQueueDescriptor *desc = [MTL4CommandQueueDescriptor new];
        desc.label = @"NVN temporal MetalFX";
        NSError *error = nil;
        queue = [g_dev newMTL4CommandQueueWithDescriptor:desc error:&error];
        event = [g_dev newSharedEvent];
        listener = [MTLSharedEventListener new];
        dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INTERACTIVE, 0);
        g_dlss_submit_q = dispatch_queue_create("dm.dlss.submit", attr);
        if (queue && event && listener && g_dlss_submit_q) {
            atomic_store(&g_dlss_has_queue, 1);
            MLOG("DLSS: temporal MetalFX on a dedicated queue");
        }
        else MLOG("DLSS: dedicated queue unavailable (%s), using the graphics queue", error ? error.localizedDescription.UTF8String : "event allocation");
    }
    if (!queue || !event || !listener || !g_dlss_submit_q) return 0;

    // Collect the unique non-nil allocations this DLSS command buffer touches (inputs, output, optional alpha constants, order buffer).
    NSMutableArray<id<MTLAllocation>> *allocs = [NSMutableArray arrayWithCapacity:(NSUInteger)(nres + 1)];
    id<MTLBuffer> order_buf = mfx_order_words();
    if (order_buf) [allocs addObject:order_buf];
    for (int i = 0; i < nres; i++) {
        id<MTLAllocation> o = res[i];
        if (!o) continue;
        int dup = 0;
        for (id<MTLAllocation> e in allocs) if (e == o) { dup = 1; break; }
        if (!dup) [allocs addObject:o];
    }

    // Seal and commit the inputs, including pending copies and sparse uploads.
    // rec_signal and rec_queue_block record queue operations in replay order.
    sub_cut_(1);
    const uint64_t ready = ++value, done = ++value;
    const uint64_t frame = atomic_load(&g_cur_frame);
    const int profile = gp_active();
    gpu_tag_begin(frame);
    rec_signal(event, ready);
    rec_queue_block(^{
        // Kick the ANE/MetalFX encode + commit onto g_dlss_submit_q immediately, then place g_q4's wait on done
        // so dm-encode can encode post-DLSS UI passes in parallel without holding g_res_commit_mu across ANE RPC.
        dispatch_async(g_dlss_submit_q, ^{ @autoreleasepool {
            static id<MTL4CommandAllocator> allocators[4];
            static id<MTLResidencySet> res_sets[4];
            static uint64_t retired[4];
            static const void *res_ptrs[4][12];
            static int res_cnt[4];
            unsigned slot = (unsigned)(ready / 2) % 4;
            int fresh = !allocators[slot] || retired[slot] > event.signaledValue;
            id<MTL4CommandAllocator> allocator = fresh ? nil : allocators[slot];
            id<MTLResidencySet> rs = fresh ? nil : res_sets[slot];
            if (!allocator) {
                allocator = [g_dev newCommandAllocatorWithDescriptor:[MTL4CommandAllocatorDescriptor new] error:nil];
                if (!allocator) MDIE("DLSS: could not allocate commands for the dedicated MetalFX queue");
                allocators[slot] = allocator;
            } else {
                [allocator reset];
            }
            if (!rs) {
                MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
                rd.initialCapacity = 16; rd.label = @"NVN temporal MetalFX";
                rs = [g_dev newResidencySetWithDescriptor:rd error:nil];
                res_sets[slot] = rs;
                res_cnt[slot] = 0;
            }
            retired[slot] = done;
            int use_local_rs = 0;
            if (rs) {
                NSUInteger cnt = allocs.count;
                int same = (int)cnt == res_cnt[slot] && cnt <= 12;
                for (NSUInteger i = 0; same && i < cnt; i++)
                    if (res_ptrs[slot][i] != (__bridge const void *)allocs[i]) same = 0;
                if (!same) {
                    [rs removeAllAllocations];
                    id<MTLAllocation> buf[12];
                    NSUInteger n = cnt <= 12 ? cnt : 12;
                    for (NSUInteger i = 0; i < n; i++) { buf[i] = allocs[i]; res_ptrs[slot][i] = (__bridge const void *)buf[i]; }
                    if (n) [rs addAllocations:buf count:n];
                    for (NSUInteger i = n; i < cnt; i++) [rs addAllocation:allocs[i]];
                    [rs commit];
                    res_cnt[slot] = cnt <= 12 ? (int)cnt : -1;
                }
                use_local_rs = 1;
            }
            id<MTL4CommandBuffer> cb = [g_dev newCommandBuffer];
            if (!cb) MDIE("DLSS: could not create a command buffer for the dedicated MetalFX queue");
            [cb beginCommandBufferWithAllocator:allocator];
            mfx_order(cb, nil, MTLOriginMake(0, 0, 0), MTLSizeMake(0, 0, 0), nil);
            encode(cb, g_dlss_q_alpha_at);
            cb_end_ex(cb, use_local_rs ? rs : nil, !use_local_rs);
            MTL4CommitOptions *opts = [MTL4CommitOptions new];
            [opts addFeedbackHandler:^(id<MTL4CommitFeedback> feedback) {
                (void)allocator; (void)rs; (void)allocs; (void)encode;
                gpu_tag_done(frame, feedback.GPUStartTime, feedback.GPUEndTime);
                if (profile && gpu_time_valid(feedback.GPUStartTime, feedback.GPUEndTime))
                    MLOG("DLSS: F%llu dedicated queue %.3f ms", (unsigned long long)frame, (feedback.GPUEndTime - feedback.GPUStartTime) * 1000.0);
                if (!feedback.error) return;
                MLOG("[RED] DLSS: dedicated MetalFX queue execution error: %s", feedback.error.description.UTF8String);
                gpu_lost_check(feedback.error, "temporal MetalFX");
                if (atomic_load(&g_gpu_lost)) return;
                // Let the graphics queue recover if the driver drops the completion
                // signal. It must still finish the producer before advancing.
                [event notifyListener:listener atValue:ready block:^(id<MTLSharedEvent> ev, uint64_t current) {
                    if (current < done && ev.signaledValue < done) ev.signaledValue = done;
                }];
            }];
            [queue waitForEvent:event value:ready];
            id<MTL4CommandBuffer> buffers[] = {cb};
            if (use_local_rs) {
                [queue commit:buffers count:1 options:opts];
                [queue signalEvent:event value:done];
            } else {
                os_unfair_lock_lock(&g_res_commit_mu);
                [queue commit:buffers count:1 options:opts];
                [queue signalEvent:event value:done];
                os_unfair_lock_unlock(&g_res_commit_mu);
            }
        } });
        // g_q4's wait under g_res_commit_mu too, as mtl_wait_gl_event's: not between a present's copy and its signal (present_copy), where the present would wait for the scaler
        os_unfair_lock_lock(&g_res_commit_mu);
        [g_q4 waitForEvent:event value:done];
        os_unfair_lock_unlock(&g_res_commit_mu);
    });
    rec_publish();
    g_last_end_relaxed = 0;
    return 1;
}
// Pre-27 fallback for output-size motion vectors (macOS / iOS 26.x, where MetalFX has no outputResolutionMotionVectorsEnabled): draw the output-size map down to the input's size
// (nearest texel: averaging dilated vectors across an edge makes motion no pixel has) into e->mv_in and scale the motion vectors by input / output. Uses sc.outputWidth / outputHeight
// (not the record's builder ow / oh, which NetworkResize leaves stale). → 0 when the texture or draw fails
static int dlss_motion_to_input(dlss_scaler *e, p_dlss *a, __strong id<MTLTexture> *mot, NSUInteger iw, NSUInteger ih) {
    id<MTLTexture> m = *mot; id<MTL4FXTemporalScaler> sc = e->sc;
    NSUInteger ow = sc.outputWidth, oh = sc.outputHeight;
    if (!dlss_motion_is_output_res(a, m, iw, ih, ow, oh)) return 1;
    if (!(m.usage & MTLTextureUsageShaderRead)) {
        m = tex_upgrade(a->tex[DLSS_MOTION], m, m.usage | MTLTextureUsageShaderRead, m.pixelFormat);
        if (!m || !(m.usage & MTLTextureUsageShaderRead)) return 0;
        *mot = m;
    }
    if (!e->mv_in || e->mv_in.pixelFormat != m.pixelFormat) {
        if (e->mv_in) defer_obj_release(e->mv_in);
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:m.pixelFormat width:sc.inputWidth height:sc.inputHeight mipmapped:NO];
        d.storageMode = MTLStorageModePrivate; d.usage = sc.motionTextureUsage | MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        e->mv_in = [g_dev newTextureWithDescriptor:d];
        if (!e->mv_in) return 0;
        e->mv_in.label = @"DLSS motion vectors at the input's size"; res_add(e->mv_in);
        static int once; if (!once++) MLOG("DLSS: the game's motion vectors are at the output's size (%lux%lu, no MVLowRes flag): drawn down to the input's %lux%lu for MetalFX", (unsigned long)m.width, (unsigned long)m.height, (unsigned long)iw, (unsigned long)ih);
    }
    int mx = a->base[DLSS_MOTION][0], my = a->base[DLSS_MOTION][1];
    NVNcopyRegion sr = {mx, my, 0, (int)ow, (int)oh, 1}, dr = {0, 0, 0, (int)iw, (int)ih, 1};
    if (!copy_t2t_draw(m, e->mv_in, 0, 0, 0, 0, &sr, &dr, 0, 0)) return 0;
    *mot = e->mv_in; a->base[DLSS_MOTION][0] = a->base[DLSS_MOTION][1] = 0;
    a->mv[0] *= (float)iw / (float)ow; a->mv[1] *= (float)ih / (float)oh;
    return 1;
}
static void dlss_eval(const p_dlss *c) {
    rp_flush();   // the passes before it land first: they write its inputs
    id<MTLTexture> col = c->tex[DLSS_COLOR] ? tex_mtl_replay(c->tex[DLSS_COLOR]) : nil, dep = c->tex[DLSS_DEPTH] ? tex_mtl_replay(c->tex[DLSS_DEPTH]) : nil, mot = c->tex[DLSS_MOTION] ? tex_mtl_replay(c->tex[DLSS_MOTION]) : nil,
                   out = c->tex[DLSS_OUTPUT] ? tex_mtl_replay(c->tex[DLSS_OUTPUT]) : nil, bias = c->tex[DLSS_BIAS] ? tex_mtl_replay(c->tex[DLSS_BIAS]) : nil;
    if (!col || !out) { static int once; if (!once++) MLOG("[RED] DLSS evaluated without %s", col ? "an output" : "an input colour"); return; }
    ua_before_read(c->tex[DLSS_COLOR], col);
    if (dep) ua_before_read(c->tex[DLSS_DEPTH], dep);
    if (mot) ua_before_read(c->tex[DLSS_MOTION], mot);
    if (bias) ua_before_read(c->tex[DLSS_BIAS], bias);
    NSUInteger iw = c->iw > 0 ? (NSUInteger)c->iw : col.width, ih = c->ih > 0 ? (NSUInteger)c->ih : col.height;
    if (bias && (c->base[DLSS_BIAS][0] < 0 || c->base[DLSS_BIAS][1] < 0 || (NSUInteger)c->base[DLSS_BIAS][0] + iw > bias.width || (NSUInteger)c->base[DLSS_BIAS][1] + ih > bias.height)) {
        static int once; if (!once++) MLOG("[RED] DLSS: the bias mask's %lux%lu texture does not hold the %lux%lu input at %d,%d; the mask is not used", (unsigned long)bias.width, (unsigned long)bias.height,
                                      (unsigned long)iw, (unsigned long)ih, c->base[DLSS_BIAS][0], c->base[DLSS_BIAS][1]);
        bias = nil;
    }
    rp_end(); enc_close_blit();
    // Diagnostic DM_NVN_DLSS_BILINEAR=1 (off by default): every evaluation takes the bilinear stand-in below, to tell MetalFX's part in a GPU fault or stall
    static int bilinear = -1; if (bilinear < 0) { const char *be = getenv("DM_NVN_DLSS_BILINEAR"); bilinear = be && atoi(be); if (bilinear) MLOG("DM_NVN_DLSS_BILINEAR: DLSS drawn bilinear (diagnostic)"); }
    dlss_scaler *e = dep && mot && !bilinear ? dlss_scaler_for(c, col, dep, mot, out, bias, iw, ih) : NULL;
    int keep_alpha = (mtl_pf_chmask(out.pixelFormat) & 8) != 0;
    id<MTLRenderPipelineState> alpha_ps = e && keep_alpha ? dlss_alpha_pso(out.pixelFormat) : nil;
    if (e && keep_alpha && !alpha_ps) e = NULL;   // a bilinear draw preserves all channels; never accept MetalFX's opaque output when alpha cannot be restored
    p_dlss a = *c;
    int native_subout = 0;
    if (!g_dlss_no_native_subout) {
        if (@available(macOS 27.0, iOS 27.0, *)) native_subout = 1;
    }
    int stage_out = 0;
    if (e) {
        NSUInteger sow = e->sc.outputWidth, soh = e->sc.outputHeight;
        int dx = a.base[DLSS_OUTPUT][0], dy = a.base[DLSS_OUTPUT][1];
        int full = !dx && !dy && sow == out.width && soh == out.height;
        if (!native_subout && !full) {
            if (dx >= 0 && dy >= 0 && (NSUInteger)dx + sow <= out.width && (NSUInteger)dy + soh <= out.height &&
                out.textureType == MTLTextureType2D && out.sampleCount == 1 && !mtl_fmt_block(out.pixelFormat)) {
                if (!e->out_stage || e->out_stage.pixelFormat != out.pixelFormat || e->out_stage.width != sow || e->out_stage.height != soh) {
                    if (e->out_stage) defer_obj_release(e->out_stage);
                    MTLTextureDescriptor *od = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:out.pixelFormat width:sow height:soh mipmapped:NO];
                    od.storageMode = MTLStorageModePrivate; od.usage = e->sc.outputTextureUsage;
                    e->out_stage = [g_dev newTextureWithDescriptor:od];
                    if (e->out_stage) { e->out_stage.label = @"DLSS staged output"; res_add(e->out_stage); res_commit(); }
                }
                if (e->out_stage) stage_out = 1;
                else {
                    static int once;
                    if (!once++) MLOG("[RED] DLSS: could not allocate %lux%lu staged output texture; scaling bilinearly", (unsigned long)sow, (unsigned long)soh);
                    e = NULL;
                }
            } else {
                static int once;
                if (!once++) MLOG("[RED] DLSS: staged output %lux%lu at %d,%d does not fit %lux%lu output texture; scaling bilinearly",
                                  (unsigned long)sow, (unsigned long)soh, dx, dy, (unsigned long)out.width, (unsigned long)out.height);
                e = NULL;
            }
        }
    }
    if (e && mot && !e->out_mv && !dlss_motion_to_input(e, &a, &mot, iw, ih)) {
        static int once; if (!once++) MLOG("[RED] DLSS: could not scale the output-size motion vectors down to the input; scaling bilinearly");
        e = NULL;
    }
    if (e && e->staged) {
        id<MTLTexture> inputs[] = {col, dep, mot, nil, bias};
        if (dlss_stage_inputs(e, &a, inputs, iw, ih)) {
            col = inputs[DLSS_COLOR]; dep = inputs[DLSS_DEPTH]; mot = inputs[DLSS_MOTION]; bias = inputs[DLSS_BIAS];
        } else {
            static int once;
            if (!once++) MLOG("[RED] DLSS: could not allocate fixed-size temporal scaler inputs; scaling bilinearly");
            e = NULL;
        }
    }
    if (!e) {
        NSUInteger ow, oh; dlss_output_size(c, out, &ow, &oh);
        int full = !c->base[DLSS_OUTPUT][0] && !c->base[DLSS_OUTPUT][1] && ow == out.width && oh == out.height;
        if (!full) ua_before_read(c->tex[DLSS_OUTPUT], out);
        NVNcopyRegion sr = {c->base[DLSS_COLOR][0], c->base[DLSS_COLOR][1], 0, (int)iw, (int)ih, 1}, dr = {c->base[DLSS_OUTPUT][0], c->base[DLSS_OUTPUT][1], 0, (int)ow, (int)oh, 1};
        if (!(out.usage & MTLTextureUsageRenderTarget) && !mtl_fmt_block(out.pixelFormat) && !fmt_int_or_ds(out.pixelFormat)) out = tex_upgrade(c->tex[DLSS_OUTPUT], out, MTLTextureUsageRenderTarget, out.pixelFormat);
        if (!copy_t2t_draw(col, out, 0, 0, 0, 0, &sr, &dr, 1, COPY_T2T_CLAMP)) { static int once; if (!once++) MLOG("[RED] DLSS: the bilinear stand-in could not draw format %lu into format %lu", (unsigned long)col.pixelFormat, (unsigned long)out.pixelFormat); }
        else ua_note_write(c->tex[DLSS_OUTPUT], out, 0, 0);
        return;
    }
    id<MTL4FXTemporalScaler> sc = e->sc;
    id<MTLTexture> sc_out = stage_out ? e->out_stage : out;
    MTLTextureUsage col_use = sc.colorTextureUsage | (keep_alpha ? MTLTextureUsageShaderRead : 0);
    MTLTextureUsage out_use = (stage_out ? 0 : sc.outputTextureUsage) | (keep_alpha ? MTLTextureUsageRenderTarget : 0);
    if ((col.usage & col_use) != col_use) col = tex_upgrade(c->tex[DLSS_COLOR], col, col_use, col.pixelFormat);
    if ((dep.usage & sc.depthTextureUsage) != sc.depthTextureUsage) dep = tex_upgrade(c->tex[DLSS_DEPTH], dep, sc.depthTextureUsage, dep.pixelFormat);
    if ((mot.usage & sc.motionTextureUsage) != sc.motionTextureUsage) mot = tex_upgrade(c->tex[DLSS_MOTION], mot, sc.motionTextureUsage, mot.pixelFormat);
    if ((out.usage & out_use) != out_use) {
        out = tex_upgrade(c->tex[DLSS_OUTPUT], out, out_use, out.pixelFormat);
        if (!stage_out) sc_out = out;
    }
    if (!e->mask) bias = nil;
    if (bias) {
        MTLTextureUsage u;
        if (@available(macOS 27.0, iOS 27.0, *)) u = sc.reactiveMaskTextureUsage;
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"   // the name before 27, and the only one those systems have
        else u = sc.reactiveTextureUsage;
#pragma clang diagnostic pop
        if ((bias.usage & u) != u) bias = tex_upgrade(c->tex[DLSS_BIAS], bias, u, bias.pixelFormat);
    }
    id<MTLTexture> expo = c->tex[DLSS_EXPOSURE] ? tex_mtl_replay(c->tex[DLSS_EXPOSURE]) : nil;
    if (expo) ua_before_read(c->tex[DLSS_EXPOSURE], expo);
    enc_close_blit();   // a usage upgrade copies through it
    ubd_land_compute();
    if (@available(macOS 27.0, iOS 27.0, *)) {} else if (a.base[DLSS_COLOR][0] || a.base[DLSS_COLOR][1] || a.base[DLSS_DEPTH][0] || a.base[DLSS_DEPTH][1] || a.base[DLSS_MOTION][0] || a.base[DLSS_MOTION][1] || (!stage_out && (a.base[DLSS_OUTPUT][0] || a.base[DLSS_OUTPUT][1])) || (bias && (a.base[DLSS_BIAS][0] || a.base[DLSS_BIAS][1]))) {
        static int once; if (!once++) MLOG("[RED] DLSS: rectangles away from the origin need macOS / iOS 27's MetalFX; taken from the origin");
    }
    const int reset = c->reset || e->fresh; e->fresh = 0;
    id<MTLBuffer> alpha_pb = nil; size_t alpha_po = 0; NSUInteger ow = sc.outputWidth, oh = sc.outputHeight;
    if (keep_alpha) {
        int sx = a.base[DLSS_COLOR][0], sy = a.base[DLSS_COLOR][1], dx = a.base[DLSS_OUTPUT][0], dy = a.base[DLSS_OUTPUT][1];
        if (sx < 0 || sy < 0 || dx < 0 || dy < 0 || (NSUInteger)sx + iw > col.width || (NSUInteger)sy + ih > col.height || (NSUInteger)dx + ow > out.width || (NSUInteger)dy + oh > out.height) {
            static int once; if (!once++) MLOG("[RED] DLSS: alpha-preserving rectangles are out of bounds; alpha is left as MetalFX wrote it");
            keep_alpha = 0;
        } else {
            alpha_po = arena_alloc(48, &alpha_pb);
            float *p = (float *)((uint8_t *)alpha_pb.contents + alpha_po);
            p[0] = sx; p[1] = sy; p[2] = (float)iw / ow; p[3] = (float)ih / oh;
            p[4] = dx; p[5] = dy; p[6] = col.width; p[7] = col.height;
            p[8] = sx + 0.5f; p[9] = sy + 0.5f; p[10] = sx + iw - 0.5f; p[11] = sy + ih - 0.5f;
        }
    }
    int dlss_full = !a.base[DLSS_OUTPUT][0] && !a.base[DLSS_OUTPUT][1] && ow == out.width && oh == out.height;
    if (!dlss_full) ua_before_read(c->tex[DLSS_OUTPUT], out);
    fam_prepare_write(out, dlss_full);
    col_cc_inv(out);
    if (sc_out && sc_out != out) col_cc_inv(sc_out);
    enc_close_blit();
    // On the real command buffer, the scaler's state set with it: on the encoding thread or dedicated DLSS submit queue when it runs (the recording's stand-in has none of MetalFX's calls), where a later
    // evaluation through the same scaler may already have been recorded
    void (^encode_scaler)(id<MTL4CommandBuffer>, id<MTL4ArgumentTable>) = ^(id<MTL4CommandBuffer> cb, id<MTL4ArgumentTable> alpha_at) {
        sc.colorTexture = col; sc.depthTexture = dep; sc.motionTexture = mot; sc.outputTexture = sc_out; sc.exposureTexture = expo; sc.reactiveMaskTexture = bias;
        sc.inputContentWidth = iw; sc.inputContentHeight = ih;
        if (@available(macOS 27.0, iOS 27.0, *)) {   // the rectangles' corners: all at the origin on the game seen, so an older system loses nothing there
            sc.colorContentOffsetX = (NSUInteger)a.base[DLSS_COLOR][0]; sc.colorContentOffsetY = (NSUInteger)a.base[DLSS_COLOR][1];
            sc.depthContentOffsetX = (NSUInteger)a.base[DLSS_DEPTH][0]; sc.depthContentOffsetY = (NSUInteger)a.base[DLSS_DEPTH][1];
            sc.motionContentOffsetX = (NSUInteger)a.base[DLSS_MOTION][0]; sc.motionContentOffsetY = (NSUInteger)a.base[DLSS_MOTION][1];
            if (bias) { sc.reactiveMaskContentOffsetX = (NSUInteger)a.base[DLSS_BIAS][0]; sc.reactiveMaskContentOffsetY = (NSUInteger)a.base[DLSS_BIAS][1]; }
            sc.outputOffsetX = stage_out ? 0 : (NSUInteger)a.base[DLSS_OUTPUT][0]; sc.outputOffsetY = stage_out ? 0 : (NSUInteger)a.base[DLSS_OUTPUT][1];
        }
        sc.motionVectorScaleX = a.mv[0]; sc.motionVectorScaleY = a.mv[1];
        sc.jitterOffsetX = a.jitter[0]; sc.jitterOffsetY = a.jitter[1];
        sc.preExposure = a.pre_exposure;
        sc.depthReversed = (a.flags & DLSS_F_DEPTH_INVERTED) != 0;
        sc.reset = reset;
        [sc encodeToCommandBuffer:cb];
        if (stage_out) {
            id<MTL4ComputeCommandEncoder> ce = [cb computeCommandEncoder];
            [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit visibilityOptions:resource_vis()];
            [ce copyFromTexture:sc_out sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
                     sourceSize:MTLSizeMake(ow, oh, 1) toTexture:out destinationSlice:0 destinationLevel:0
              destinationOrigin:MTLOriginMake((NSUInteger)a.base[DLSS_OUTPUT][0], (NSUInteger)a.base[DLSS_OUTPUT][1], 0)];
            [ce barrierAfterStages:MTLStageBlit beforeQueueStages:MTLStageAll visibilityOptions:resource_vis()];
            [ce endEncoding];
        }
        if (keep_alpha) {
            MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
            rp.colorAttachments[0].texture = out; rp.colorAttachments[0].loadAction = MTLLoadActionLoad; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTL4RenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
            [en barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()];
            [en setArgumentTable:alpha_at atStages:MTLRenderStageFragment];
            [alpha_at setTexture:col.gpuResourceID atIndex:0]; [alpha_at setSamplerState:g_dlss_alpha_samp.gpuResourceID atIndex:0];
            [alpha_at setAddress:alpha_pb.gpuAddress + alpha_po atIndex:0];
            [en setViewport:(MTLViewport){a.base[DLSS_OUTPUT][0], a.base[DLSS_OUTPUT][1], ow, oh, 0, 1}];
            [en setScissorRect:(MTLScissorRect){(NSUInteger)a.base[DLSS_OUTPUT][0], (NSUInteger)a.base[DLSS_OUTPUT][1], ow, oh}];
            // encode_scaler runs on the encoding thread (DM_NVN_ENC_THREAD=1) and/or dedicated DLSS submit queue;
            // replay-thread barrier state was already cleared by dlss_queue_encode() or mfx_order(g_cb, ...).
            [en setRenderPipelineState:alpha_ps]; [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; m4_end_local(en);
        }
    };
    __unsafe_unretained id<MTLAllocation> dlss_res[] = {col, dep, mot, sc_out, out, expo, bias, alpha_pb};
    if (!dlss_queue_encode(encode_scaler, dlss_res, (int)(sizeof dlss_res / sizeof *dlss_res))) {
        mfx_order(g_cb, nil, MTLOriginMake(0, 0, 0), MTLSizeMake(0, 0, 0), nil);
        rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) { dlss_queue_drain(); encode_scaler(cb, g_dlss_alpha_at); });
    }
    ua_note_write(c->tex[DLSS_OUTPUT], out, 0, 0);
}

// The colour channels a Metal format has, as a channel write mask: a clear whose mask covers them all writes every texel whole (FINAL FANTASY TACTICS - The Ivalice Chronicles clears an
// R8 render target with mask 0x1)
static unsigned mtl_pf_chmask(MTLPixelFormat pf) {
    switch ((int)pf) {
        case 1: return 0x8;                                                                                      // A8
        case 10: case 11: case 12: case 13: case 14: case 20: case 22: case 23: case 24: case 25: case 53: case 54: case 55: return 0x1;   // R8 / R16 / R32
        case 30: case 31: case 32: case 33: case 34: case 60: case 62: case 63: case 64: case 65: case 103: case 104: case 105: return 0x3;   // RG8 / RG16 / RG32
        case 40: case 92: case 93: return 0x7;                                                                   // B5G6R5 / RG11B10F / RGB9E5
    }
    return 0xf;
}
// GPU: clear a texture region with the given value (previously mislisted as a no-op, called 5 times at initialization; the initial value of a Metal private texture is undefined, and the game relies on the cleared initial value).
// Whole level and whole face, all four channels written -> open one clear-only render pass (layered via renderTargetArrayLength when nz > 1; the hardware converts the clear value by the texture format, including integer and depth);
// View with changed format: clear on that view. Partial colour regions / channel masks use a triangle and preserve everything else.
static void clear_tex_tri(id<MTLTexture> t, unsigned lv, unsigned l0, const p_clear_tex *c);
// Partial-region all-zero colour texture clear via zero_buf copy (as clear_rect_zero for OP_CLEAR_COLOR):
// avoids opening a full-target load+store render pass (and avoids queuing extra render encoders on partial UI/probe clears).
static int clear_tex_rect_zero(id<MTLTexture> t, id<MTLTexture> whole, unsigned lv, unsigned l0, int nz, const p_clear_tex *c) {
    MTLPixelFormat pf = t.pixelFormat;
    MTLTextureType tt = t.textureType;
    if (tt == MTLTextureType2DMultisample || tt == MTLTextureType2DMultisampleArray || tt == MTLTextureType3D || tt == MTLTextureTypeTextureBuffer) return 0;
    if ((c->mask & mtl_pf_chmask(pf)) != mtl_pf_chmask(pf)) return 0;
    int zc = c->is_uint ? (!c->c.u[0] && !c->c.u[1] && !c->c.u[2] && !c->c.u[3])
                        : (c->c.f[0] == 0.f && c->c.f[1] == 0.f && c->c.f[2] == 0.f && c->c.f[3] == 0.f);
    if (!zc) return 0;
    size_t bpp = mtl_pf_bytes(pf);
    if (!bpp || (t != whole && mtl_pf_bytes(whole.pixelFormat) != bpp)) return 0;
    if (!fam_is_valid(whole)) return 0;
    NSUInteger w = MAX(t.width >> lv, 1u), h = MAX(t.height >> lv, 1u);
    long x0 = MAX(c->r.xoffset, 0), y0 = MAX(c->r.yoffset, 0);
    long x1 = MIN((long)c->r.xoffset + c->r.width, (long)w), y1 = MIN((long)c->r.yoffset + c->r.height, (long)h);
    if (x1 <= x0 || y1 <= y0) return 1;
    size_t row = (size_t)(x1 - x0) * bpp;
    id<MTLBuffer> zb = zero_buf(row);
    if (!zb) return 0;
    rp_end();
    if (lv == 0) ua_before_read(c->tex, whole);
    long step = MAX(1L, MIN(y1 - y0, (long)(zb.length / row)));
    for (int z = 0; z < nz; z++) {
        NSUInteger sl = l0 + (NSUInteger)c->r.zoffset + (NSUInteger)z;
        for (long y = y0; y < y1; y += step) {
            long n = MIN(step, y1 - y);
            enc_b_copy_buffer_texture(blit(), zb, 0, row, row * (size_t)n,
                MTLSizeMake((NSUInteger)(x1 - x0), (NSUInteger)n, 1), t, sl, lv,
                MTLOriginMake((NSUInteger)x0, (NSUInteger)y, 0));
        }
    }
    return 1;
}
// Whole-level, full-mask, single-slice color ClearTexture folded into DM_NVN_LAZY_CLEAR so the next pass that attaches the target takes it as MTLLoadActionClear instead of opening a standalone clear pass + reload.
static int lc_push_tex(const p_clear_tex *c) {
    if (!lc_on() || !g_cb) return 0;
    const tex_t *t = c->tex;
    if (!t || !t->serial || t->magic != MAGIC('T', 'E', 'X', 0) || (t->pool && t->pool->magic != MAGIC('P', 'O', 'O', 'L'))) return 0;
    if (t->d.target == NVN_TEXTURE_TARGET_3D || t->d.target == NVN_TEXTURE_TARGET_BUFFER ||
        t->d.target == NVN_TEXTURE_TARGET_1D || t->d.target == NVN_TEXTURE_TARGET_1D_ARRAY) return 0;
    if (fmt_depth(t->d.format) || nvn_fmt_bc(t->d.format) || tex_from_storage(t) || gsb_target(t) || mtl_tex_movie_active(t)) return 0;
    if (c->r.xoffset || c->r.yoffset || c->r.zoffset < 0 || (c->r.depth && c->r.depth != 1)) return 0;
    unsigned lv = c->has_view && c->view.set_levels ? c->view.base_level : 0;
    uint32_t lw = 0, lh = 0; tex_lsize(t, MIN(lv, 32u), &lw, &lh, NULL);
    if (!lw || !lh || (uint32_t)c->r.width != lw || (uint32_t)c->r.height != lh) return 0;
    uint32_t fmt = c->has_view && c->view.set_format ? c->view.format : t->d.format;
    uint32_t vpf = 0; uint8_t swz[4];
    if (!nvn_fmt_to_mtl(fmt, &vpf, swz) || !vpf || mtl_fmt_depth((MTLPixelFormat)vpf) || mtl_fmt_block((MTLPixelFormat)vpf) ||
        vpf == MTLPixelFormatStencil8 || vpf == MTLPixelFormatA8Unorm || vpf == MTLPixelFormatX32_Stencil8 || vpf == MTLPixelFormatRGB9E5Float) return 0;
    unsigned chm = mtl_pf_chmask((MTLPixelFormat)vpf);
    if ((c->mask & chm) != chm) return 0;
    tex_t other;
    if (bcp_find(t, &other)) return 0;
    id<MTLTexture> mt = tex_get(t->serial);
    if (obj_is_tex(mt) && !(mt.usage & MTLTextureUsageRenderTarget) && mt.sampleCount > 1) return 0;
    if (g_enc) rp_end();
    else lc_push();
    sub_haz_tex(t, SUB_HAZ_RTMD_TEX);
    fb_snap_invalidate(t->serial);
    PD("X ser=%llu view format %#x region %d,%d,%d %dx%dx%d mask %#x %s %g,%g,%g,%g (lazy)", t->serial, c->has_view && c->view.set_format ? c->view.format : -1,
       c->r.xoffset, c->r.yoffset, c->r.zoffset, c->r.width, c->r.height, c->r.depth, c->mask,
       c->is_uint ? "ui" : "f", c->is_uint ? (double)c->c.u[0] : c->c.f[0], c->is_uint ? (double)c->c.u[1] : c->c.f[1], c->is_uint ? (double)c->c.u[2] : c->c.f[2], c->is_uint ? (double)c->c.u[3] : c->c.f[3]);
    lc_group ng = {0};
    ng.rt.n = 1; ng.ctex[0] = *t; ng.rt.color[0] = &ng.ctex[0];
    if (c->has_view) { ng.rt.cview[0] = c->view; ng.rt.has_cview[0] = 1; }
    unsigned l0 = (c->has_view && c->view.set_layers ? c->view.min_layer : 0) + (unsigned)c->r.zoffset;
    int multi_layer = t->d.target == NVN_TEXTURE_TARGET_2D_ARRAY || t->d.target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY ||
                      t->d.target == NVN_TEXTURE_TARGET_CUBEMAP || t->d.target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY;
    if (c->r.zoffset || multi_layer) {
        ng.rt.has_cview[0] = 1; ng.rt.cview[0].set_layers = 1; ng.rt.cview[0].min_layer = l0; ng.rt.cview[0].nlayers = 1;
    }
    ng.clear_c[0] = 1;
    ng.cc[0] = c->is_uint ? MTLClearColorMake(c->c.u[0], c->c.u[1], c->c.u[2], c->c.u[3]) : MTLClearColorMake(c->c.f[0], c->c.f[1], c->c.f[2], c->c.f[3]);
    ng.clear_c_bar[0] = g_fb_bar + 1; ng.bar = g_fb_bar;
    lc_push_group(&ng);
    return 1;
}
static void clear_tex(const p_clear_tex *c) {
    if (g_nbcp && !g_enc) bcp_flush();
    rp_flush();   // materialize pending R.clear_* in order before clear_tex_rect_zero / clear_tex_tri / whole clear
    if (g_nlc && c->tex) lc_land_tex(c->tex);
    sub_haz_tex(c->tex, SUB_HAZ_RTMD_TEX);
    id<MTLTexture> t = tex_mtl_all(c->tex); sparse_gpu_wrote(c->tex); tu_wrote(t);
    if (c->tex) fb_snap_invalidate(c->tex->serial);
    tex_t pair; int paired = t && bcp_before(c->tex, t, &pair);   // a side of a compressed-alias pair: filled first, the cleared region goes into its other side after
    PD("X ser=%llu view format %#x region %d,%d,%d %dx%dx%d mask %#x %s %g,%g,%g,%g", c->tex ? c->tex->serial : 0ull, c->has_view && c->view.set_format ? c->view.format : -1, c->r.xoffset, c->r.yoffset, c->r.zoffset, c->r.width, c->r.height, c->r.depth, c->mask,
       c->is_uint ? "ui" : "f", c->is_uint ? (double)c->c.u[0] : c->c.f[0], c->is_uint ? (double)c->c.u[1] : c->c.f[1], c->is_uint ? (double)c->c.u[2] : c->c.f[2], c->is_uint ? (double)c->c.u[3] : c->c.f[3]);
    if (!t) return;
    unsigned lv = c->has_view && c->view.set_levels ? c->view.base_level : 0, l0 = c->has_view && c->view.set_layers ? c->view.min_layer : 0;
    NSUInteger w = MAX(t.width >> lv, 1u), h = MAX(t.height >> lv, 1u);
    int is3d = t.textureType == MTLTextureType3D, nz = c->r.depth ? c->r.depth : 1;
    if (!(t.usage & MTLTextureUsageRenderTarget) && !mtl_fmt_block(t.pixelFormat) && t.sampleCount == 1)
        t = tex_upgrade(c->tex, t, MTLTextureUsageRenderTarget, t.pixelFormat);   // a clear of a texture made without render-target use (packaged): give it that use
    if (c->has_view && c->view.set_format) {   // View with changed format: the clear value is interpreted in the view format (all 5 of the game's calls are the ui version with an integer view), and the clear is done on a view of the same format
        uint32_t vpf = 0; uint8_t swz[4];
        if (!nvn_fmt_to_mtl(c->view.format, &vpf, swz) || !vpf) { RED_ONCE(42, "texture clear view format %#x has no equivalent", c->view.format); return; }
        if (tex_need_pfv(t.pixelFormat, (MTLPixelFormat)vpf) && !(t.usage & MTLTextureUsagePixelFormatView)) t = tex_upgrade_pfv(c->tex, t, (MTLPixelFormat)vpf);
        if (tex_need_pfv(t.pixelFormat, (MTLPixelFormat)vpf)) {
            id<MTLTexture> v = [t newTextureViewWithPixelFormat:(MTLPixelFormat)vpf];
            if (!v) { RED_ONCE(43, "texture clear: cannot create the view: format %lu → %u", (unsigned long)t.pixelFormat, vpf); return; }
            defer_obj_unref(v);   // Metal 4 render encoders do not retain attachments; keep the temporary view alive until this submission completes
            t = v;
        }
    }
    id<MTLTexture> whole = t.parentTexture ? t.parentTexture : t;
    MTLPixelFormat pf = t.pixelFormat;
    int depth = pf == MTLPixelFormatDepth32Float || pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float_Stencil8, stencil = pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatDepth32Float_Stencil8;
    if (c->r.xoffset || c->r.yoffset || (NSUInteger)c->r.width != w || (NSUInteger)c->r.height != h || (c->mask & mtl_pf_chmask(pf)) != mtl_pf_chmask(pf)
        || !(t.usage & MTLTextureUsageRenderTarget)) {
        if (!depth && !stencil) {
            if (clear_tex_rect_zero(t, whole, lv, l0, nz, c)) {
                gsb_store(c->tex, whole, lv, (is3d ? 0 : l0) + (unsigned)c->r.zoffset, (unsigned)nz, &c->r);
                if (paired) bcp_after_to(c->tex, &pair, lv, l0 + (unsigned)c->r.zoffset, &c->r);
                if (lv == 0) ua_note_write(c->tex, whole, 0, 0);
                return;
            }
            if (t.usage & MTLTextureUsageRenderTarget) {
                if (lv == 0) ua_before_read(c->tex, whole);
                fam_prepare_write(whole, 0);
                clear_tex_tri(t, lv, l0, c);
                gsb_store(c->tex, whole, lv, (is3d ? 0 : l0) + (unsigned)c->r.zoffset, (unsigned)nz, &c->r);   // the clear writes the storage too, as a render pass does (rt_mirror_flush)
                if (paired) bcp_after_to(c->tex, &pair, lv, l0 + (unsigned)c->r.zoffset, &c->r);
                if (lv == 0) ua_note_write(c->tex, whole, 0, 0);
                return;
            }
        }
        RED_ONCE(44, "texture clear case not implemented: region %d,%d %dx%d (level size %lux%lu) mask %#x render-target capable %d (format %#x flags %#x)", c->r.xoffset, c->r.yoffset, c->r.width, c->r.height,
                 (unsigned long)w, (unsigned long)h, c->mask, !!(t.usage & MTLTextureUsageRenderTarget), c->tex->d.format, c->tex->d.flags);
        return;
    }
    rp_end(); enc_close_blit();
    MTLTextureType tt = t.textureType;
    NSUInteger total_slices = is3d ? mip_extent(t.depth, lv) : t.arrayLength * (tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray ? 6 : 1);
    int layered = nz > 1 && c->r.zoffset >= 0
        && (is3d || tt == MTLTextureType2DArray || tt == MTLTextureTypeCube || tt == MTLTextureTypeCubeArray || tt == MTLTextureType2DMultisampleArray)
        && (is3d ? 0 : (NSUInteger)l0) + (NSUInteger)c->r.zoffset + (NSUInteger)nz <= total_slices;
    for (int z = 0, step = layered ? nz : 1; z < nz; z += step) {
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        MTLRenderPassAttachmentDescriptor *a = depth ? rp.depthAttachment : stencil ? rp.stencilAttachment : rp.colorAttachments[0];
        a.texture = t; a.level = lv; a.loadAction = MTLLoadActionClear; a.storeAction = MTLStoreActionStore;
        if (is3d) a.depthPlane = (NSUInteger)(c->r.zoffset + z); else a.slice = (NSUInteger)l0 + (NSUInteger)(c->r.zoffset + z);
        if (layered) rp.renderTargetArrayLength = (NSUInteger)nz;
        if (depth) { rp.depthAttachment.clearDepth = pf == MTLPixelFormatDepth16Unorm ? nvn_depth16_clear_value(c->c.f[0]) : c->c.f[0];
            if (stencil) { rp.stencilAttachment.texture = t; rp.stencilAttachment.level = lv; rp.stencilAttachment.slice = a.slice; rp.stencilAttachment.loadAction = MTLLoadActionClear;
                           rp.stencilAttachment.storeAction = MTLStoreActionStore; rp.stencilAttachment.clearStencil = c->c.u[1]; } }
        else if (stencil) rp.stencilAttachment.clearStencil = c->c.u[0];
        else rp.colorAttachments[0].clearColor = c->is_uint ? MTLClearColorMake(c->c.u[0], c->c.u[1], c->c.u[2], c->c.u[3]) : MTLClearColorMake(c->c.f[0], c->c.f[1], c->c.f[2], c->c.f[3]);
        enc_r_end(enc_r_begin(rp));
    }
    fam_mark_valid(whole);
    if (depth || stencil) return;
    gsb_store(c->tex, whole, lv, (is3d ? 0 : l0) + (unsigned)c->r.zoffset, (unsigned)nz, &c->r);
    if (paired) bcp_after_to(c->tex, &pair, lv, l0 + (unsigned)c->r.zoffset, &c->r);
    if (lv == 0) {
        int zc = c->is_uint ? (!c->c.u[0] && !c->c.u[1] && !c->c.u[2] && !c->c.u[3])
                            : (c->c.f[0] == 0.f && c->c.f[1] == 0.f && c->c.f[2] == 0.f && c->c.f[3] == 0.f);
        ua_note_write(c->tex, whole, 1, zc);
    }
}

// Color-filterable and renderable pixel formats supported by Metal's generateMipmapsForTexture:.
static int mip_batch_pf_ok(MTLPixelFormat pf) {
    switch (pf) {
        case MTLPixelFormatR8Unorm: case MTLPixelFormatR8Snorm:
        case MTLPixelFormatRG8Unorm: case MTLPixelFormatRG8Snorm:
        case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatRGBA8Unorm_sRGB: case MTLPixelFormatRGBA8Snorm:
        case MTLPixelFormatBGRA8Unorm: case MTLPixelFormatBGRA8Unorm_sRGB:
        case MTLPixelFormatR16Unorm: case MTLPixelFormatR16Snorm: case MTLPixelFormatR16Float:
        case MTLPixelFormatRG16Unorm: case MTLPixelFormatRG16Snorm: case MTLPixelFormatRG16Float:
        case MTLPixelFormatRGBA16Unorm: case MTLPixelFormatRGBA16Snorm: case MTLPixelFormatRGBA16Float:
        case MTLPixelFormatRGB10A2Unorm: case MTLPixelFormatBGR10A2Unorm: case MTLPixelFormatRG11B10Float:
            return 1;
        case MTLPixelFormatR32Float: case MTLPixelFormatRG32Float: case MTLPixelFormatRGBA32Float:
            return g_dev.supports32BitFloatFiltering ? 1 : 0;
        default: return 0;
    }
}
// Coalesce consecutive full-level linear mipmap downsamples (lv -> lv+1 -> ... -> lv+n) on the same slice of a
// 2D/array/cube single-sample color texture into one Metal 4 generateMipmapsForTexture: call on a level/slice view.
// Avoids opening N separate render passes (each with MTLStageAll barriers and views) when engines generate mip chains via CopyTextureToTexture.
static const uint8_t *copy_t2t_mip_batch(const uint8_t *p) {
    const tex_t *t0 = NULL;
    unsigned sl0 = 0, slice0 = 0;
    int n = 0;
    const uint8_t *next = p;
    for (; n < 16; n++) {
        op_hdr h;
        memcpy(&h, next, sizeof h);
        if (h.op != OP_COPY_T2T || h.size < sizeof h + sizeof(p_copy_t2t)) break;
        const p_copy_t2t *c = (const void *)(next + sizeof h);
        const tex_t *s = c->src, *d = c->dst;
        if (!s || !d || !s->serial || s->serial != d->serial ||
            s->magic != MAGIC('T', 'E', 'X', 0) || d->magic != MAGIC('T', 'E', 'X', 0)) break;
        if ((c->flags & NVN_COPY_FLAGS_LINEAR_FILTER_BIT) == 0 ||
            (c->flags & ~(NVN_COPY_FLAGS_ENGINE_2D_BIT | NVN_COPY_FLAGS_LINEAR_FILTER_BIT)) != 0) break;
        if ((c->has_sv && c->sv.set_format && c->sv.format != s->d.format) ||
            (c->has_dv && c->dv.set_format && c->dv.format != d->d.format) ||
            (c->has_sv && c->sv.set_swizzle) || (c->has_dv && c->dv.set_swizzle)) break;
        if ((s->d.target != NVN_TEXTURE_TARGET_2D && s->d.target != NVN_TEXTURE_TARGET_2D_ARRAY &&
             s->d.target != NVN_TEXTURE_TARGET_CUBEMAP && s->d.target != NVN_TEXTURE_TARGET_CUBEMAP_ARRAY) ||
            s->d.samples > 1 || fmt_depth(s->d.format) || nvn_fmt_bc(s->d.format)) break;
        if ((c->sr.depth && c->sr.depth != 1) || (c->dr.depth && c->dr.depth != 1) ||
            c->sr.xoffset || c->sr.yoffset || c->dr.xoffset || c->dr.yoffset) break;
        unsigned sl = c->has_sv && c->sv.set_levels ? c->sv.base_level : 0;
        unsigned dl = c->has_dv && c->dv.set_levels ? c->dv.base_level : 0;
        if (dl != sl + 1) break;
        unsigned s_slice = (c->has_sv && c->sv.set_layers ? c->sv.min_layer : 0) + (unsigned)c->sr.zoffset;
        unsigned d_slice = (c->has_dv && c->dv.set_layers ? c->dv.min_layer : 0) + (unsigned)c->dr.zoffset;
        if (s_slice != d_slice) break;
        uint32_t sw = MAX(s->d.width >> sl, 1u), sh = MAX(s->d.height >> sl, 1u);
        uint32_t dw = MAX(d->d.width >> dl, 1u), dh = MAX(d->d.height >> dl, 1u);
        if ((uint32_t)c->sr.width != sw || (uint32_t)c->sr.height != sh ||
            (uint32_t)c->dr.width != dw || (uint32_t)c->dr.height != dh || (sw == dw && sh == dh)) break;
        if (n == 0) {
            if (gsb_target(s)) break;
            tex_t pair;
            if (bcp_find(s, &pair)) break;
            t0 = s; sl0 = sl; slice0 = s_slice;
        } else {
            if (s->serial != t0->serial || sl != sl0 + (unsigned)n || s_slice != slice0) break;
        }
        next += h.size;
    }
    if (n < 2) return p;
    rp_defer_clears_or_flush();
    sub_haz_tex(t0, SUB_HAZ_LC | SUB_HAZ_RTMD_TEX | SUB_HAZ_RTMD_ALIAS);
    id<MTLTexture> mt = tex_mtl_all(t0);
    if (!mt || mt.isSparse || mt.sampleCount != 1 || mt.width != t0->d.width || mt.height != t0->d.height ||
        !mip_batch_pf_ok(mt.pixelFormat) || !fam_is_valid(mt) || sl0 + (unsigned)n >= mt.mipmapLevelCount) return p;
    MTLTextureSwizzleChannels sw = mt.swizzle;
    if (sw.red != MTLTextureSwizzleRed || sw.green != MTLTextureSwizzleGreen ||
        sw.blue != MTLTextureSwizzleBlue || sw.alpha != MTLTextureSwizzleAlpha) return p;
    NSUInteger max_slices = mt.arrayLength * (mt.textureType == MTLTextureTypeCube || mt.textureType == MTLTextureTypeCubeArray ? 6u : 1u);
    if (slice0 >= max_slices) return p;
    id<MTLTexture> view = mt;
    if (sl0 != 0 || (NSUInteger)n + 1u != mt.mipmapLevelCount || mt.textureType != MTLTextureType2D || mt.arrayLength != 1) {
        view = [mt newTextureViewWithPixelFormat:mt.pixelFormat textureType:MTLTextureType2D
                                          levels:NSMakeRange(sl0, (NSUInteger)n + 1u)
                                          slices:NSMakeRange(slice0, 1)];
        if (!view) return p;
        defer_obj_unref(view);
    }
    if (sl0 == 0) ua_before_read(t0, mt);
    sparse_gpu_wrote(t0);
    tu_wrote(mt);
    enc_b_gen_mips(blit(), view);
    fam_mark_valid(mt);
    fb_snap_invalidate(t0->serial);
    PD("T mip_batch ser=%llu lv%u..%u sl%u (%d steps)", t0->serial, sl0, sl0 + (unsigned)n, slice0, n);
    return next;
}

// Consecutive full clears of independent colour textures can use one render encoder. The load
// actions still perform exactly the same conversions. Leave regions, views and storage aliases
// on the individual path, where their extra work is ordered between commands.
static const uint8_t *clear_tex_batch(const uint8_t *p) {
    const p_clear_tex *clears[8];
    __strong id<MTLTexture> textures[8] = {nil};
    int n = 0;
    const uint8_t *next = p;
    size_t pixel_bytes = 0;
    for (; n < 8; n++) {
        op_hdr h;
        memcpy(&h, next, sizeof h);
        if (h.op != OP_CLEAR_TEX || h.size < sizeof h + sizeof(p_clear_tex)) break;
        const p_clear_tex *c = (const void *)(next + sizeof h);
        const tex_t *t = c->tex;
        if (!t || t->magic != MAGIC('T', 'E', 'X', 0) || (t->pool && t->pool->magic != MAGIC('P', 'O', 'O', 'L')) ||
            t->d.target != NVN_TEXTURE_TARGET_2D || t->d.samples > 1 || fmt_depth(t->d.format) || nvn_fmt_bc(t->d.format) ||
            (c->has_view && (c->view.set_format || (c->view.set_levels && c->view.base_level) || (c->view.set_layers && c->view.min_layer))) ||
            c->r.xoffset || c->r.yoffset || c->r.zoffset || c->r.depth != 1 || gsb_target(t)) break;
        if (tex_from_storage(t) || mtl_tex_movie_active(t)) break;
        tex_t other;
        if (bcp_find(t, &other)) break;
        id<MTLTexture> mt = tex_get(t->serial);
        if (!obj_is_tex(mt) || mt.storageMode != MTLStorageModePrivate || mt.parentTexture || mt.buffer || mt.isSparse ||
            mtl_fmt_depth(mt.pixelFormat) || mtl_fmt_block(mt.pixelFormat) || !(mt.usage & MTLTextureUsageRenderTarget) ||
            mt.textureType != MTLTextureType2D || mt.sampleCount != 1 || mt.width != (NSUInteger)c->r.width || mt.height != (NSUInteger)c->r.height ||
            (n && (mt.width != textures[0].width || mt.height != textures[0].height))) break;
        unsigned mask = mtl_pf_chmask(mt.pixelFormat);
        size_t bpp = mtl_pf_block_bytes(mt.pixelFormat);
        if ((c->mask & mask) != mask || !bpp || pixel_bytes + bpp > 32) break;
        // The clear touches only the private Metal texture. A shared guest base can still link
        // the writes through the alias metadata, so keep those clears separate as well.
        int aliases = 0;
        for (int i = 0; i < n; i++) {
            const tex_t *previous = clears[i]->tex;
            if (textures[i] == mt || (mt.heap && textures[i].heap == mt.heap) || (t->mem && t->mem == previous->mem)) { aliases = 1; break; }
        }
        if (aliases) break;
        clears[n] = c;
        textures[n] = mt;
        pixel_bytes += bpp;
        next += h.size;
    }
    if (n < 2) return p;
    rp_flush();
    if (g_nlc) for (int i = 0; i < n; i++) lc_land_tex(clears[i]->tex);
    enc_close_blit();
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    for (int i = 0; i < n; i++) {
        const p_clear_tex *c = clears[i];
        MTLRenderPassColorAttachmentDescriptor *a = rp.colorAttachments[i];
        a.texture = textures[i]; a.loadAction = MTLLoadActionClear; a.storeAction = MTLStoreActionStore;
        a.clearColor = c->is_uint ? MTLClearColorMake(c->c.u[0], c->c.u[1], c->c.u[2], c->c.u[3]) : MTLClearColorMake(c->c.f[0], c->c.f[1], c->c.f[2], c->c.f[3]);
    }
    enc_r_end(enc_r_begin(rp));
    for (int i = 0; i < n; i++) {
        const p_clear_tex *c = clears[i];
        id<MTLTexture> mt = textures[i];
        sparse_gpu_wrote(c->tex); tu_wrote(mt); fam_mark_valid(mt);
        fb_snap_invalidate(c->tex->serial);
        const int zero = c->is_uint ? !(c->c.u[0] || c->c.u[1] || c->c.u[2] || c->c.u[3]) : !(c->c.f[0] || c->c.f[1] || c->c.f[2] || c->c.f[3]);
        ua_note_write(c->tex, mt, 1, zero);
    }
    PD("X batched %d full colour clears", n);
    return next;
}

// Context description of one submit (mtl_sub_commit captures raw counters and formats only when the command buffer errors)
static cctx_t cctx_take(void) {
    static uint64_t p_pass, p_up, p_reup, p_ser; uint64_t up = 0, reup = 0; mtl_pkg_stats(&up, &reup);
    pthread_mutex_lock(&g_deferred_mu); unsigned long nd = (unsigned long)g_deferred.count; pthread_mutex_unlock(&g_deferred_mu);
    cctx_t r = { atomic_load(&g_cur_frame), g_stat_pass - p_pass, up - p_up, reup - p_reup, g_ser_gen - p_ser, nd };
    p_pass = g_stat_pass; p_up = up; p_reup = reup; p_ser = g_ser_gen; return r;
}
// Hand a submission to the GPU in segments (DM_NVN_CUT=draw count, 0 = off; default 64): when the game holds back the next frame's submit until this frame's GPU work is done (The Legend of Zelda: Breath of the Wild: the main thread's nvnSyncWait on the fence of the frame just submitted),
// the GPU sits idle for the milliseconds the host spends translating inside the submit (in the shrine each frame is GPU 13 ms + translation 7 ms back to back). Each time this many draws have accumulated, the command buffer encoded so far is committed between two passes: the GPU runs the earlier passes while the CPU translates the later ones.
// Cut only when no encoder is open and no pass is deferred / merged / hoisted; commit this batch's uploads first (later draws use them). The fence signal and completion work stay on the last segment only: the queue executes in commit order and every encoder starts with a queue barrier
// A buffer → texture copy is cut after as well, at the next pass boundary whatever the draw count (g_cut_copy, set by copy_b2t). It can run while the host encodes the rest.
// The cut starts the already encoded work promptly. Record-time staging handles a source recycled by the CPU before encoding even reaches the copy (hle_nvn.c).
static int cut_draws(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_CUT"); v = e ? atoi(e) : 64; MLOG("segmented submission: a segment is submitted between passes every %d draws (DM_NVN_CUT, 0 = off)", v); } return v; }
static uint64_t g_cut_draw0, g_cuts, g_copy_cuts;
// The count starts with the submission (mtl_sub_begin). It used to start at the submission's first sub_cut, which only a render target change reaches (OP_SET_RT): the draws a
// submission makes into the target it inherited, before its first target change, were never counted, and the first segment came that many draws late
static void sub_cut_begin(void) { g_cut_draw0 = g_stat_draw; }
// Whether a segment may end here, the pass aside: pass_split_try ends a pass only when the commit after it will be made
static int sub_cut_ready(void) {
    int n = cut_draws();
    return g_cb && (g_cut_copy || (n > 0 && g_stat_draw - g_cut_draw0 >= (uint64_t)n)) && !g_rp.rt_merged;
}
static int cut_busy_limit(void) {
    static int lim = -1;
    if (lim < 0) {
        const char *e = getenv("DM_NVN_CUT_BUSY");
        lim = e ? atoi(e) : 1;
        if (lim < 0) lim = 1;
        if (lim != 1) MLOG("segmented submission: busy limit %d (DM_NVN_CUT_BUSY; 0 = every cut commits, N = commit while fewer than N commits are in flight)", lim);
    }
    return lim;
}
static void sub_cut_(int force) {
    if (g_enc || (!force && !sub_cut_ready())) return;
    // The cut is there so that the GPU does not sit idle while the host encodes. With earlier work still running, queueing many command buffers triggers kernel stalls on Metal's one
    // submission queue (docs/reference/frame-rate.md). Live GPU progress is read from g_q4's shared event (rx_inflight) rather than addFeedbackHandler, which lags GPU completion by
    // 0.17–1.2 ms. On the encode thread (rec_on() && rx_merge_on()), the segment is still split here and held on the encode thread (REC_CMT_SEG) until rx_inflight() < lim, so submit-thread
    // lookahead cannot collapse the rest of the frame into one command buffer. A copy still commits immediately (REC_CMT_NOW), as its data must land. DM_NVN_CUT_BUSY=0: every cut commits;
    // DM_NVN_CUT_BUSY=N: commit while fewer than N commits are in flight (default 1: only when earlier work on g_q4 has finished)
    int lim = cut_busy_limit();
    int can_hold = !force && lim > 0 && !g_cut_copy && (!seg_ts() || ts_on());
    if (can_hold && (!rec_on() || !rx_merge_on()) && rx_inflight() >= (uint64_t)lim) {
        if (ts_on()) { ts_boundary(); g_seg++; g_seg_work = 0; }
        g_cut_draw0 = g_stat_draw; return; }
    sub_quiesce_encoders(0);
    if (ts_on()) ts_boundary();
    if (g_cut_copy) g_copy_cuts++;
    g_cut_copy = 0;
    cb_seal();   // before the segment's state list is taken
    uint64_t f = atomic_load(&g_cur_frame); gpu_tag_begin(f);
    uint32_t k = g_seg++; g_seg_work = 0; seg_clk *sc = NULL;   // reports encoded so far keep this segment's GPU times (seg_ts)
    if (seg_ts()) { if (!g_sclk) { g_sclk = calloc(1, sizeof *g_sclk); if (!g_sclk) MDIE("segment clock allocation failed"); atomic_store(&g_sclk->refs, 1); } sc = g_sclk; atomic_fetch_add(&sc->refs, 1); if (k < SEG_CLK_N) sc->cm[sc->ncm++] = (uint16_t)k; }   // this command buffer ends with segment k (seg_idle_before, sub_place)
    cbs_list *cbs = cbs_take(); uint64_t cbs_fence = g_fence + 1; cbs_fly_put(cbs_fence, cbs);
    DmCommitFB *o = [DmCommitFB new]; o->gpu_tag = f + 1;
    atomic_fetch_add(&g_seg_inflight, 1);
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> cb) {
        atomic_fetch_sub(&g_seg_inflight, 1);
        gpu_tag_done(f, cb.GPUStartTime, cb.GPUEndTime);
        if (sc) { if (k < SEG_CLK_N) { atomic_store(&sc->t[k][0], gpu_s_guest_ns(cb.GPUStartTime)); atomic_store(&sc->t[k][1], gpu_s_guest_ns(cb.GPUEndTime)); } seg_clk_put(sc); }
        if (cb.error) { atomic_store(&g_last_commit_error, 1); static int k; if (k++ < 8) MLOG("[RED] segment command buffer execution error: %s", cb.error.description.UTF8String); res_top_once(cb.error); }
        char where[64]; snprintf(where, sizeof where, "fence %llu, segment %u", (unsigned long long)cbs_fence, k); cbs_feedback(cbs, cb.error, where);
        gpu_lost_check(cb.error, "segment");
    }];
    cb_commit(o, (can_hold && rec_on() && rx_merge_on()) ? REC_CMT_SEG : REC_CMT_NOW);
    if (rec_on()) rec_publish();   // the segment reaches the encode thread now, not when its block of records fills
    g_cb = rec_cb_new();
    [g_cb beginCommandBufferWithAllocator:g_alloc4[g_alloc_cur]];   // one allocator encodes several command buffers in sequence; it is reset only once its fence (the last segment) has passed, when a later submission starts
    g_cut_draw0 = g_stat_draw;
    if (!g_cuts++) MLOG("segmented submission: first segment submitted at frame %llu pass %llu", (unsigned long long)f, (unsigned long long)g_stat_pass);
}
static void sub_cut(void) { sub_cut_(0); }
// A long render pass is one segment: Breath of the Wild draws 2,700 of its 4,100 draws a frame into the G-buffer, and the GPU, done with the shadow passes before it,
// waited for the whole pass to be translated (about 2.5 ms of the 9 ms frame at 120 fps on the Mac). With no segment left on the GPU and DM_NVN_PASS_SPLIT draws (default 256,
// 0 = off) encoded since the last cut, the pass is ended (its attachments stored), the segment committed, and the next draw opens the pass again, loading them. Each split
// costs a store and a load of the attachments, so it is taken only while the GPU would otherwise wait
// A split is taken only when sub_cut will commit after it (sub_cut_ready): otherwise the pass would be
// stored and loaded for nothing (DM_NVN_CUT=0, or above DM_NVN_PASS_SPLIT)
static uint64_t g_pass_splits, g_split_pass, g_split_skip_pass; static int g_split_n;   // g_split_n: splits of the pass g_split_pass so far
static int pass_split_draws(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_PASS_SPLIT"); v = e ? atoi(e) : 256; } return v; }
static int pass_split_max(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_PASS_SPLIT_MAX"); v = e ? atoi(e) : 2; } return v; }   // per NVN pass: each split stores and loads its attachments
static int pass_split_enough_left(int min_draws) {
    if (!g_exec_next || g_ret_n > 8) return 1;
    op_cursor cur = {.p = g_exec_next};
    for (int k = 0; k < g_ret_n; k++) cur.ret[cur.ret_n++] = g_ret[k];
    int draws = 0;
    for (int guard = 0; guard < 2048; guard++) {
        const uint8_t *q; op_hdr hq; const void *aq;
        if (!op_next(&cur, &q, &hq, &aq)) break;
        switch (hq.op) {
            case OP_DRAW: case OP_DRAW_IDX: case OP_MULTI_DRAW:
                if (++draws >= min_draws) return 1;
                break;
            case OP_SET_RT: {
                const p_set_rt *r = aq;
                int empty = !r->depth; for (int k = 0; k < r->n && k < 8; k++) if (r->color[k]) empty = 0;
                if (empty) break;
                const p_set_rt *cur_rt = g_rp.rt_sub ? &g_rp.rt_super : &R.rt;
                if (!rt_same(cur_rt, r) && !((rtsub_on() || rt_sub_depth_on()) && rt_prefix(cur_rt, r))) return 0;
                break;
            }
            case OP_DISPATCH: case OP_COPY_T2T: case OP_COPY_B2T: case OP_COPY_T2B:
            case OP_CLEAR_TEX: case OP_CLEAR_COLOR: case OP_CLEAR_DS:
            case OP_DRAW_TEX: case OP_DLSS: case OP_RT_DISPATCH: case OP_AS_BUILD: case OP_AS_COPY:
                return 0;
            default: break;
        }
    }
    return draws >= min_draws;
}
static void pass_split_try(void) {
    int n = pass_split_draws();
    if (n <= 0 || !g_enc) return;
    // Each pass split stores and reloads every attachment of the open pass (2 * att_bytes of DRAM traffic).
    // Scale the draw threshold and remaining-draws floor with attachment footprint (1x up to 24 MiB, up to 4x for wide MRT G-buffers)
    // so small-target passes still split promptly while wide G-buffers avoid expensive mid-pass flushes for modest draw counts.
    uint64_t mult = g_pass.att_bytes > (24ull << 20) ? (g_pass.att_bytes + (24ull << 20) - 1) / (24ull << 20) : 1;
    if (mult > 4) mult = 4;
    int eff_n = (int)((uint64_t)n * mult);
    int lim = cut_busy_limit();
    if (g_stat_draw - g_cut_draw0 < (uint64_t)eff_n || rx_work_pending() || (lim > 0 && rx_inflight() >= (uint64_t)lim) || !sub_cut_ready()) return;
    if (g_rp.sm_pass || g_split_skip_pass == g_setrt_n) return;
    if (g_split_pass != g_setrt_n) { g_split_pass = g_setrt_n; g_split_n = 0; }
    if (pass_split_max() > 0 && g_split_n >= pass_split_max()) return;
    if (!pass_split_enough_left(MAX(eff_n / 4, 16))) { g_split_skip_pass = g_setrt_n; return; }
    g_split_n++;
    rp_end();
    sub_cut(); g_split_resume = 1;
    if (!g_pass_splits++) MLOG("pass split: a long render pass was ended and its segment committed while the GPU had nothing to do (DM_NVN_PASS_SPLIT=%d, eff=%d, att=%.1f MB, frame %llu pass %llu)", n, eff_n, (double)g_pass.att_bytes / (1024.0 * 1024.0), (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass);
}
uint64_t mtl_pass_splits(void) { return g_pass_splits; }
uint64_t mtl_cut_count(void) { return g_cuts; }
uint64_t mtl_copy_cut_count(void) { return g_copy_cuts; }

// ---------- Clears a load action cannot express ----------
// A colour clear issued inside an open render pass, with a partial channel mask or with a scissor smaller than the target, and a depth / stencil clear with a scissor inside an
// open pass (Tears of the Kingdom issues all of them) are drawn as one triangle over the whole pass in the render encoder. It writes the clear value into the masked channels of
// that attachment, or the depth / the stencil bits of the clear's write mask, inside the scissor, with the depth test ALWAYS and no visibility counting. The value is read from
// the frame arena through the triangle's own argument tables (the draws' g_vt / g_ft are put back after it), so the pipelines depend only on the pass formats, the slot and the
// mask. Clears the load action expresses keep it. Adapted from MacNativeGames' clear_quad / clear_ds_quad (github.com/ly05010419/MacNativeGames, MIT).
static id<MTLLibrary> clr_lib(void) {   // clr_vs (the triangle, depth from buffer 0) and clr_fs_<slot>_<float|uint|int> (that colour slot's value from buffer 0): dm/gfx/msl/clear.metal
    static id<MTLLibrary> lib; static int failed;
    if (lib || failed) return lib;
    NSError *e = nil; lib = host_lib("clear", &e);
    if (!lib) { failed = 1; MLOG("[RED] clear-triangle shaders: no library: %s", e.localizedDescription.UTF8String); }
    return lib;
}
typedef struct { int32_t slot, kind, mask; uint32_t cfmt[8], dfmt, sfmt, samples; } clr_key;   // slot -1: a depth / stencil clear (no fragment function)
static id<MTLRenderPipelineState> clr_pso(const clr_key *k) {
    static NSMutableDictionary<NSData *, id<MTLRenderPipelineState>> *cache; if (!cache) cache = [NSMutableDictionary dictionary];
    NSData *kd = [NSData dataWithBytes:k length:sizeof *k]; id<MTLRenderPipelineState> ps = cache[kd]; if (ps) return ps;
    id<MTLLibrary> lib = clr_lib(); if (!lib) return nil;
    static const char *ty[3] = {"float", "uint", "int"};
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [lib newFunctionWithName:@"clr_vs"]; if (k->slot >= 0) d.fragmentFunction = [lib newFunctionWithName:[NSString stringWithFormat:@"clr_fs_%d_%s", k->slot, ty[k->kind]]];
    for (int i = 0; i < 8; i++) if (k->cfmt[i]) { d.colorAttachments[i].pixelFormat = (MTLPixelFormat)k->cfmt[i]; d.colorAttachments[i].writeMask = MTLColorWriteMaskNone; }   // the other attachments stay as they are
    if (k->slot >= 0) d.colorAttachments[k->slot].writeMask = mtl_color_write_mask((MTLPixelFormat)k->cfmt[k->slot], (uint32_t)k->mask);
    d.depthAttachmentPixelFormat = (MTLPixelFormat)k->dfmt; d.stencilAttachmentPixelFormat = (MTLPixelFormat)k->sfmt; d.rasterSampleCount = k->samples ? k->samples : 1;
    NSError *e = nil; ps = dev_rps(d, &e);
    if (!ps) { static int n; if (n++ < 4) MLOG("[RED] cannot create the clear-triangle pipeline (slot %d color format %u depth %u stencil %u samples %u): %s; this clear is skipped", k->slot, k->slot >= 0 ? k->cfmt[k->slot] : 0, k->dfmt, k->sfmt, k->samples, e.localizedDescription.UTF8String); return nil; }
    cache[kd] = ps; return ps;
}
static id<MTLDepthStencilState> clr_dss(int dw, unsigned sm) {   // depth ALWAYS, written when dw; stencil ALWAYS → REPLACE through write mask sm (no stencil test when 0)
    static id<MTLDepthStencilState> c[2][256];
    if (c[dw][sm]) return c[dw][sm];
    MTLDepthStencilDescriptor *d = [MTLDepthStencilDescriptor new]; d.depthCompareFunction = MTLCompareFunctionAlways; d.depthWriteEnabled = dw != 0;
    if (sm) { MTLStencilDescriptor *st = [MTLStencilDescriptor new]; st.stencilCompareFunction = MTLCompareFunctionAlways; st.stencilFailureOperation = st.depthFailureOperation = MTLStencilOperationKeep;
        st.depthStencilPassOperation = MTLStencilOperationReplace; st.readMask = 0xff; st.writeMask = sm; d.frontFaceStencil = d.backFaceStencil = st; }
    return c[dw][sm] = [g_dev newDepthStencilStateWithDescriptor:d];
}
static int clr_scissor(MTLScissorRect *sc) {   // the clear's scissor in the open pass, clamped as for draws; 0 = empty
    NSUInteger tw = g_pass.tw, th = g_pass.th; *sc = (MTLScissorRect){0, 0, tw, th};
    if (!R.has_sc) return tw && th;
    long x0 = R.sc.x < 0 ? 0 : R.sc.x, y0 = R.sc.y < 0 ? 0 : R.sc.y, x1 = (long)R.sc.x + R.sc.w, y1 = (long)R.sc.y + R.sc.h;
    if (x1 > (long)tw) x1 = (long)tw; if (y1 > (long)th) y1 = (long)th;
    if (x1 <= x0 || y1 <= y0) return 0;
    *sc = (MTLScissorRect){(NSUInteger)x0, (NSUInteger)y0, (NSUInteger)(x1 - x0), (NSUInteger)(y1 - y0)}; return 1;
}
static void clr_tri(id<MTL4RenderCommandEncoder> en, id<MTLRenderPipelineState> ps, id<MTLDepthStencilState> ds, MTLScissorRect sc, const uint32_t val[4], float z, uint32_t sref, NSUInteger tw, NSUInteger th) {
    static id<MTL4ArgumentTable> vt, ft;
    if (!ft) { NSError *e = nil; MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new]; ad.maxBufferBindCount = 1;
        vt = rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]); ft = vt ? rec_table([g_dev newArgumentTableWithDescriptor:ad error:&e]) : nil;
        if (!ft) { vt = nil; static int n; if (!n++) MLOG("[RED] cannot create the clear-triangle argument table: %s; this clear is skipped", e.localizedDescription.UTF8String); return; } }
    id<MTLBuffer> b; size_t o = arena_alloc(32, &b); uint8_t *p = (uint8_t *)b.contents + o; memcpy(p, val, 16); memcpy(p + 16, &z, 4);   // colour at 0, depth at 16
    at_addr(ft, b.gpuAddress + o, 0, "clear table slot", 0); at_addr(vt, b.gpuAddress + o + 16, 0, "clear table slot", 0);
    [en setArgumentTable:vt atStages:MTLRenderStageVertex]; [en setArgumentTable:ft atStages:MTLRenderStageFragment];
    enc_r_pso(en, ps); g_enc_pso = nil; enc_r_dss(en, ds); g_enc_dss = nil;   // the next draw sets its own again
    if (g_rp.vis) { enc_r_visibility(en, MTLVisibilityResultModeDisabled, 0); g_rp.vis = 0; }   // not counted by an occlusion query; the next counted draw turns counting back on
    enc_r_viewport(en, (MTLViewport){0, 0, (double)tw, (double)th, 0, 1}); enc_r_scissor(en, sc);
    enc_r_cull(en, MTLCullModeNone); enc_r_fill(en, MTLTriangleFillModeFill); enc_r_depth_bias(en, 0, 0, 0); enc_r_depth_clip(en, YES); enc_r_stencil_ref(en, sref, sref);
    if ((id)en == (id)g_enc) {
        if (g_dbnd_hw > 0) { static const float off[2] = {0, 1}; enc_dbnd(en, off); }   // a clear inside an active pass is not depth-bounds tested; ED_DBND tracks the encoder state
        g_ed.ok &= ED_DBND;
    } else g_ed.ok = 0;
    enc_r_draw(en, MTLPrimitiveTypeTriangle, 0, 3);
    [en setArgumentTable:g_vt atStages:MTLRenderStageVertex]; [en setArgumentTable:g_ft atStages:MTLRenderStageFragment];
}
static void clear_tex_tri(id<MTLTexture> t, unsigned lv, unsigned l0, const p_clear_tex *c) {
    int mask = c->mask & mtl_pf_chmask(t.pixelFormat); if (!mask) return;
    NSUInteger w = MAX(t.width >> lv, 1u), h = MAX(t.height >> lv, 1u);
    long x0 = MAX(c->r.xoffset, 0), y0 = MAX(c->r.yoffset, 0);
    long x1 = MIN((long)c->r.xoffset + c->r.width, (long)w), y1 = MIN((long)c->r.yoffset + c->r.height, (long)h);
    if (x1 <= x0 || y1 <= y0) return;
    int kind = pf_int_kind(t.pixelFormat);
    clr_key k = {0}; k.kind = kind; k.mask = mask; k.cfmt[0] = t.pixelFormat; k.samples = t.sampleCount;
    id<MTLRenderPipelineState> ps = clr_pso(&k); id<MTLDepthStencilState> ds = clr_dss(0, 0); if (!ps || !ds) return;
    uint32_t v[4];
    for (int i = 0; i < 4; i++) {
        if (c->is_uint && kind) { v[i] = c->c.u[i]; continue; }
        float f = c->is_uint ? (float)c->c.u[i] : c->c.f[i]; int32_t si;
        if (kind == 1) v[i] = f > 0 ? (f < 4294967040.f ? (uint32_t)f : 0xffffffffu) : 0;
        else if (kind == 2) { si = !(f == f) ? 0 : f >= 2147483520.f ? INT32_MAX : f <= -2147483648.f ? INT32_MIN : (int32_t)f; memcpy(&v[i], &si, 4); }
        else memcpy(&v[i], &f, 4);
    }
    rp_end(); enc_close_blit();
    for (int z = 0, nz = c->r.depth ? c->r.depth : 1; z < nz; z++) {
        MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
        rp.colorAttachments[0].texture = t; rp.colorAttachments[0].level = lv;
        if (t.textureType == MTLTextureType3D) rp.colorAttachments[0].depthPlane = c->r.zoffset + z;
        else rp.colorAttachments[0].slice = l0 + c->r.zoffset + z;
        rp.colorAttachments[0].loadAction = MTLLoadActionLoad; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        id<MTL4RenderCommandEncoder> en = enc_r_begin(rp);
        clr_tri(en, ps, ds, (MTLScissorRect){x0,y0,x1-x0,y1-y0}, v, 0, 0, w, h); enc_r_end(en);
    }
}
static void clr_note(int slot, int depth, int stencil) {   // as udc_note_draw for a draw: the attachment was written (unwritten-attachment store)
    if (slot >= 0 && slot < 8) g_rp.att_wrote |= (uint16_t)(1u << (slot + 2));
    if (depth) g_rp.att_wrote |= FB_DS_DEPTH;
    if (stencil) g_rp.att_wrote |= FB_DS_STENCIL;
    for (int i = 0; i < g_nsd; i++) { sd_att *t = &g_sd[i];
        if ((t->depth == 0 && slot >= 0 && t->idx == slot) || (t->depth == 1 && depth) || (t->depth == 2 && stencil)) { t->wrote = t->rast = 1; t->wwhy = 2; } }
}
static uint64_t g_clr_tri[2];   // clears drawn as a triangle: colour, depth / stencil
static void clear_color_tri(const p_clear_color *c) {
    int slot = c->index, mask = c->mask & 0xf;
    if (!mask || slot < 0 || slot >= 8 || slot >= R.rt.n || !R.rt.color[slot]) return;
    id<MTL4RenderCommandEncoder> en = rp_begin();   // a clear outside a pass opens it as a draw would (pending clears land first)
    if (en && !g_pass.cfmt[slot] && (g_rp.mode || g_rp.dual_c0)) { rp_end(); en = rp_begin(); }   // opened without this attachment (a clear-only or dual-source color-0-only pass): reopen with all of them
    if (!en) return;
    int at = slot;
    if (!g_pass.cfmt[at] && (g_pass.dup_omit >> slot & 1))   // a slot attached twice is attached only once (rt_dup_omit): clear whichever sibling is attached
        for (int j = 0; j < R.rt.n && j < 8; j++) if (g_pass.cfmt[j] && rt_slot_same(&R.rt, j, slot)) { at = j; break; }
    if (!g_pass.cfmt[at]) { PD("c %llu color-clear triangle skipped: slot %d is not in this pass", g_stat_pass, slot); return; }
    MTLScissorRect sc; if (!clr_scissor(&sc)) { PD("c %llu color-clear triangle skipped: empty scissor slot %d", g_stat_pass, slot); return; }
    int kind = pf_int_kind((MTLPixelFormat)g_pass.cfmt[at]);
    clr_key k; memset(&k, 0, sizeof k); k.slot = at; k.kind = kind; k.mask = mask; memcpy(k.cfmt, g_pass.cfmt, sizeof k.cfmt); k.dfmt = g_pass.dfmt; k.sfmt = g_pass.sfmt; k.samples = g_pass.samples;
    id<MTLRenderPipelineState> ps = clr_pso(&k); id<MTLDepthStencilState> ds = clr_dss(0, 0); if (!ps || !ds) return;
    uint32_t v[4];
    for (int i = 0; i < 4; i++) { float f = c->rgba[i]; int32_t si;   // integer attachments take the value converted, as a load-action clear does
        if (kind == 1) v[i] = f > 0 ? (f < 4294967040.f ? (uint32_t)f : 0xffffffffu) : 0;
        else if (kind == 2) { si = !(f == f) ? 0 : f >= 2147483520.f ? INT32_MAX : f <= -2147483648.f ? INT32_MIN : (int32_t)f; memcpy(&v[i], &si, 4); }
        else memcpy(&v[i], &f, 4); }
    clr_tri(en, ps, ds, sc, v, 0, 0, g_pass.tw, g_pass.th); clr_note(at, 0, 0); g_ua_rp_bar = g_fb_bar;
    fb_pass_sync(); g_fb_wmask |= 1u << at; fb_snap_invalidate(R.rt.color[at]->serial);
    if (!g_clr_tri[0]++) MLOG("mid-pass / partial-mask / partial-scissor color clear: drawn as a full-pass triangle (first case pass %llu slot %d mask %#x scissor %lu,%lu %lux%lu)", g_stat_pass, at, mask,
                              (unsigned long)sc.x, (unsigned long)sc.y, (unsigned long)sc.width, (unsigned long)sc.height);
    PD("c %llu color clear drawn as a triangle slot%d ser=%llu mask=%#x scissor=%lu,%lu,%lu,%lu color=%g,%g,%g,%g", g_stat_pass, at, (unsigned long long)R.rt.color[at]->serial, mask,
       (unsigned long)sc.x, (unsigned long)sc.y, (unsigned long)sc.width, (unsigned long)sc.height, c->rgba[0], c->rgba[1], c->rgba[2], c->rgba[3]);
}
static void clear_ds_tri(const p_clear_ds *c) {
    unsigned want_s = (unsigned)c->stencil_mask & 0xff;
    if (!c->depth_mask && !want_s) return;
    if (g_enc) {
        fb_pass_sync();
        fb_ds_before_write((c->depth_mask && g_pass.hd ? FB_DS_DEPTH : 0) | (want_s && g_pass.hs ? FB_DS_STENCIL : 0));
    }
    id<MTL4RenderCommandEncoder> en = rp_begin();
    if (en && g_rp.mode && ((c->depth_mask && !g_pass.hd) || (want_s && !g_pass.hs))) { rp_end(); en = rp_begin(); }   // opened without the depth or stencil plane (a clear-only pass): reopen with all attachments
    if (!en) return;
    int dw = c->depth_mask && g_pass.hd; unsigned sm = g_pass.hs ? want_s : 0;
    if (!dw && !sm) return;
    MTLScissorRect sc; if (!clr_scissor(&sc)) { PD("c %llu depth-stencil clear triangle skipped: empty scissor", g_stat_pass); return; }
    clr_key k; memset(&k, 0, sizeof k); k.slot = -1; memcpy(k.cfmt, g_pass.cfmt, sizeof k.cfmt); k.dfmt = g_pass.dfmt; k.sfmt = g_pass.sfmt; k.samples = g_pass.samples;
    id<MTLRenderPipelineState> ps = clr_pso(&k); id<MTLDepthStencilState> ds = clr_dss(dw, sm); if (!ps || !ds) return;
    float z = c->depth > 0 ? (c->depth < 1 ? c->depth : 1) : 0;   // as clearDepth: within [0, 1] (NaN → 0)
    const uint32_t v[4] = {0};
    clr_tri(en, ps, ds, sc, v, z, (uint32_t)c->stencil & 0xff, g_pass.tw, g_pass.th); clr_note(-1, dw, sm != 0);
    fbd_add((long)sc.x, (long)sc.y, (long)(sc.x + sc.width), (long)(sc.y + sc.height));
    if (R.rt.depth) fb_snap_invalidate(R.rt.depth->serial);
    fb_ds_note_write((dw ? FB_DS_DEPTH : 0) | (sm ? FB_DS_STENCIL : 0));
    if (!g_clr_tri[1]++) MLOG("mid-pass scissored depth-stencil clear: drawn as a full-pass triangle (first case pass %llu depth %d stencil mask %#x scissor %lu,%lu %lux%lu)", g_stat_pass, dw, sm,
                              (unsigned long)sc.x, (unsigned long)sc.y, (unsigned long)sc.width, (unsigned long)sc.height);
    PD("c %llu depth-stencil clear drawn as a triangle ser=%llu depth=%g(%d) stencil=%d mask=%#x scissor=%lu,%lu,%lu,%lu", g_stat_pass, R.rt.depth ? (unsigned long long)R.rt.depth->serial : 0ull, z, dw, c->stencil, sm,
       (unsigned long)sc.x, (unsigned long)sc.y, (unsigned long)sc.width, (unsigned long)sc.height);
}

static int draw_copy_overlap(uint64_t a, uint64_t n, uint64_t b, uint64_t m) {
    return n && m && (a <= b ? b - a < n : a - b < m);
}
// Latest copy touching a range. A partly overwritten range is read from the real
// destination after landing the batch. A write also checks sources (WAR).
static const draw_copy *draw_copy_hit(uint64_t addr, uint64_t n, int write) {
    for (int i = g_ndraw_copy; i-- > 0;) {
        const draw_copy *c = &g_draw_copy[i];
        if (draw_copy_overlap(addr, n, c->dst, c->size) || (write && draw_copy_overlap(addr, n, c->src, c->size))) return c;
    }
    return NULL;
}
static int draw_copy_defer(uint64_t src, uint64_t dst, uint64_t n) {
    if (g_ndraw_copy == sizeof g_draw_copy / sizeof g_draw_copy[0] || g_pass_swrite || g_rp.rt_merged || g_rp.rt_sub_ever ||
        g_rp.sm_pass || g_rp.fsp_pass || g_unb || g_rp.mode || n > DRAW_COPY_BYTES || ((src | dst) & 3) ||
        n > UINT64_MAX - src || n > UINT64_MAX - dst || draw_copy_overlap(src, n, dst, n)) return 0;
    if (dst != g_rp.draw_copy_ib) {
        int i = 0;
        while (i < 16 && S.vbuf[i].address != dst) i++;
        if (i == 16) return 0;
    }
    // Vertex fetch can start earlier than a blit. Only forward a source with no
    // earlier GPU writer, including other addresses for the same sparse pages.
    if (nvn_sparse_gen() || g_sbw_over || pend_hits(src, n) || sbw_hits(src, src + n) || hw_sub_hits(src, src + n) ||
        gw_live(src, src + n) || gsb_held((const void *)(uintptr_t)src, n) || ubd_hits(dst, dst + n)) return 0;
    for (int i = 0; i < g_ndraw_copy; i++) if (draw_copy_overlap(dst, n, g_draw_copy[i].src, g_draw_copy[i].size)) return 0;
    for (int i = -1; i < R.rt.n; i++) {
        const tex_t *t = i < 0 ? R.rt.depth : R.rt.color[i];
        if (t && t->mem && (!t->L.size || draw_copy_overlap(src, n, (uintptr_t)t->mem, t->L.size) ||
                             draw_copy_overlap(dst, n, (uintptr_t)t->mem, t->L.size))) return 0;
    }
    return 1;
}
// Small CPU-clean CopyBufferToBuffer inside an open render pass (e.g. engines that upload per-pass
// constants from a staging ring via CopyBufferToBuffer rather than UpdateUniformBuffer) can go through
// the deferred uniform-update path instead of ending the pass and forcing a TBDR tile store/reload.
// Draws that bind dst as a UBO read its shadow directly; any non-UBO read or later encoder lands it in order.
static int sub_copy_defer_ub(uint64_t src, uint64_t dst, uint64_t n) {
    if (!ubd_on() || g_nubd >= UBD_MAX || n > UBQ_MAX ||
        n > UINT64_MAX - src || n > UINT64_MAX - dst || draw_copy_overlap(src, n, dst, n)) return 0;
    if (g_sbw_over || pend_hits(src, n) || sbw_hits(src, src + n) || hw_sub_hits(src, src + n) ||
        gw_live(src, src + n) || gsb_held((const void *)(uintptr_t)src, n) || ubd_hits(src, src + n) ||
        draw_copy_hit(src, n, 0) || draw_copy_hit(dst, n, 1) ||
        nvn_sparse_read_alias(src, src + n) || !nvn_host_readable(src, n)) return 0;
    const p_set_rt *cur_rt = g_rp.rt_sub ? &g_rp.rt_super : &R.rt;
    int dst_sparse = g_rp.sm_pass && nvn_sparse_read_alias(dst, dst + n);
    for (int i = -1; i < cur_rt->n; i++) {
        const tex_t *t = i < 0 ? cur_rt->depth : cur_rt->color[i];
        if (t && t->mem && (!t->L.size || draw_copy_overlap(src, n, (uintptr_t)t->mem, t->L.size))) return 0;
        // A later layer may still load its attachment. A copy into that storage must land first.
        if (g_rp.sm_pass && t && t->mem && (draw_copy_overlap(dst, n, (uintptr_t)t->mem, t->L.size) ||
            (dst_sparse && (t->L.size > UINT64_MAX - (uintptr_t)t->mem ||
                            nvn_sparse_read_alias((uintptr_t)t->mem, (uintptr_t)t->mem + t->L.size))))) return 0;
    }
    uint64_t plo = 0, phi = 0; uint32_t pflags = 0;
    if (!mtl_pool_span_flags(src, &plo, &phi, &pflags) || (pflags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) || src + n > phi) return 0;
    void *sb = NULL, *db = NULL; uint64_t so = 0, dof = 0;
    if (!mtl_addr(src, n, &sb, &so) || !mtl_addr(dst, n, &db, &dof)) return 0;
    id<MTLBuffer> sbuf = (__bridge id<MTLBuffer>)sb;
    if (!sbuf || sbuf.storageMode != MTLStorageModeShared || !sbuf.contents) return 0;
    if (g_gml_on) {
        pthread_mutex_lock(&g_gsr_mu);
        uint64_t gi = g_gsr_n++ % GSR_N;
        g_gsr[gi].fence = g_fence + 1; g_gsr[gi].lo = src; g_gsr[gi].hi = src + n;
        pthread_mutex_unlock(&g_gsr_mu);
    }
    g_mdx_epoch++;
    mtl_sub_update((const uint8_t *)sbuf.contents + so, dst, n);
    g_ubd_has_copy = 1;
    nvn_buffer_write_ranges(dst, n, buffer_copy_note);
    return 1;
}
// Only directly bound, read-only resources can cross the postponed writes.
// Indirect handles, storage writes and buffer textures keep normal copy order.
static int draw_copy_shader_ok(NvShader *sh, int st) {
    if (!sh) return 1;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        if (b->rw || b->atom) return 0;
        switch (b->kind) {
        case NVN_RB_CBUF: {
            if (b->reg >= 16) return 0;
            const p_bind_buf *u = &S.ubo[st][b->reg];
            if (u->addr && (!u->size || u->size > UINT64_MAX - 255 || draw_copy_hit(u->addr, ub_bound(u->size), 0))) return 0;
            break;
        }
        case NVN_RB_TEX: {
            if (b->reg >= NTEX || b->dtt == MTLTextureTypeTextureBuffer) return 0;
            int tid = bound_tex_id(bound_tex(st, b->reg));
            os_unfair_lock_lock(&g_rmu);
            const tex_t *t = tid >= 0 && tid < g_ntreg && g_treg[tid].ok ? &g_treg[tid].t : NULL;
            int conflict = !t || g_treg[tid].gone || t->d.target == NVN_TEXTURE_TARGET_BUFFER ||
                           (t->mem && (!t->L.size || draw_copy_hit((uintptr_t)t->mem, t->L.size, 0)));
            os_unfair_lock_unlock(&g_rmu);
            if (conflict) return 0;
            break;
        }
        case NVN_RB_SAMP: case NVN_RB_SAMPT: case NVN_RB_SAMPI: case NVN_RB_C1: case NVN_RB_SUPPORT:
        case NVN_RB_CBSIZE: case NVN_RB_BORDER: case NVN_RB_PUSH: break;
        default: return 0;
        }
    }
    return 1;
}
// Resolve only bytes this direct draw can fetch. Games often bind a whole
// dynamic vertex buffer and overwrite just the prefix named by these indices.
static int draw_copy_inputs(p_draw_idx *di, NVNbufferRange forwarded[16], unsigned *mask) {
    if (pool_gen_cur() != g_draw_copy_pool_gen || nvn_sparse_gen() || di->ind || di->mdi_cnt || di->count <= 0 || (di->itype != 1 && di->itype != 2) ||
        di->prim != NVN_DRAW_PRIMITIVE_TRIANGLES || S.tf_on || S.rast_discard || !S.prog) return 0;
    NvProg *pr = PROG_GET(S.prog);
    if (!pr || !pr->sh[0] || pr->sh[0]->stage != 0 || pr->sh[2] || pr->sh[3] || pr->sh[4] ||
        !draw_copy_shader_ok(pr->sh[0], 0) || !draw_copy_shader_ok(pr->sh[1], 1)) return 0;
    uint64_t bytes = (uint64_t)di->count << di->itype;
    const draw_copy *c = draw_copy_hit(di->ibuf, bytes, 0);
    if (c) {
        if (di->ibuf < c->dst || bytes > c->dst + c->size - di->ibuf) return 0;
        di->ibuf = c->src + (di->ibuf - c->dst);
    }
    const nvn_refl *rf = &pr->sh[0]->rf;
    for (unsigned streams = vs_streams(rf); streams; streams &= streams - 1) {
        int s = __builtin_ctz(streams);
        NVNbufferRange range = S.vbuf[s];
        if (!range.address || !range.size) continue;
        c = draw_copy_hit(range.address, range.size, 0);
        if (!c) continue;
        uint64_t n = range.size;
        if (range.address < c->dst || n > c->dst + c->size - range.address) {
            if (bytes > DRAW_COPY_BYTES) return 0;
            n = vbuf_draw_bytes(s, rf, NULL, di);
            if (!n || n > range.size) return 0;
            c = draw_copy_hit(range.address, n, 0);
            if (!c) continue;
            if (range.address < c->dst || n > c->dst + c->size - range.address) return 0;
        }
        forwarded[s] = (NVNbufferRange){c->src + (range.address - c->dst), n};
        *mask |= 1u << s;
    }
    return 1;
}
static void draw_copy_indexed(const p_draw_idx *di) {
    NVNbufferRange forwarded[16], saved[16];
    unsigned mask = 0;
    p_draw_idx local = *di;
    if (!draw_copy_inputs(&local, forwarded, &mask)) { rp_end(); draw_(NULL, di); return; }
    for (unsigned m = mask; m; m &= m - 1) {
        int s = __builtin_ctz(m); saved[s] = S.vbuf[s];
        state_vbuf_range(s, forwarded[s]);
    }
    const uint8_t *next = g_exec_next; g_exec_next = NULL; // these bindings belong to this draw alone
    uint64_t pass = g_stat_pass;
    draw_(NULL, &local);
    g_exec_next = next;
    for (unsigned m = mask; m; m &= m - 1) {
        int s = __builtin_ctz(m);
        state_vbuf_range(s, saved[s]);
    }
    if (g_enc && pass != g_stat_pass) rp_end(); // an internal split landed the copies; order these last source reads as well
}
static int draw_binding_op(uint32_t op) {   // changes draw state without accessing guest buffer data
    switch (op) {
        case OP_VIEWPORTS: case OP_SCISSOR: case OP_DEPTH_RANGE: case OP_BIND_PROGRAM: case OP_BIND_STATE: case OP_BIND_VATTR: case OP_BIND_VSTREAM: case OP_BIND_VBUF: case OP_BIND_VBUF1:
        case OP_BIND_UBO: case OP_BIND_UBO_SMALL: case OP_BIND_SSBO: case OP_BIND_TEX: case OP_BIND_TEX1: case OP_BIND_SAMP: case OP_BIND_IMG: case OP_STENCIL: case OP_POLY_OFFSET: case OP_BLEND_COLOR:
        case OP_ALPHA_REF: case OP_PUSH_CONST: case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS: case OP_PATCH_SIZE: case OP_LINE_WIDTH: case OP_VP_SWIZZLE: case OP_PRIM_RESTART: case OP_RAST_DISCARD: return 1;
        default: return 0;
    }
}
static int unb_keeps(uint32_t op) {   // state an open pass carries over to the targets set again (see g_unb)
    return draw_binding_op(op) || op == OP_SET_RT || op == OP_SET_TEX_POOL || op == OP_SET_SAMP_POOL || op == OP_JUMP || op == OP_CALL;
}
static int unb_keeps_barrier(const void *a) {
    if (!a) return 0;
    uint32_t bits; memcpy(&bits, a, 4);
    enum { UNB_BAR_OK = NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT |
                        NVN_BARRIER_INVALIDATE_TEXTURE_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_DESCRIPTOR_BIT |
                        NVN_BARRIER_INVALIDATE_ZCULL_BIT };
    return !(bits & ~UNB_BAR_OK);
}
static inline int rpa_tri_prim(int prim) {
    return prim == NVN_DRAW_PRIMITIVE_TRIANGLES || prim == NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP || prim == NVN_DRAW_PRIMITIVE_TRIANGLE_FAN ||
           prim == NVN_DRAW_PRIMITIVE_QUADS || prim == NVN_DRAW_PRIMITIVE_QUAD_STRIP;
}
static void rpa_draw_far(NSUInteger tw, NSUInteger th, int has_sc, const p_scissor *sc, int has_vp, const float vp[4], int use_vp, NSUInteger *dw, NSUInteger *dh) {
    long x1 = has_sc ? MAX((long)sc->x + sc->w, 1) : (long)tw;
    long y1 = has_sc ? MAX((long)sc->y + sc->h, 1) : (long)th;
    if (use_vp && has_vp && isfinite(vp[0]) && isfinite(vp[1]) && isfinite(vp[2]) && isfinite(vp[3])) {
        double vx1 = fmax((double)vp[0], (double)vp[0] + (double)vp[2]);
        double vy1 = fmax((double)vp[1], (double)vp[1] + (double)vp[3]);
        long vix = vx1 <= 1.0 ? 1 : (vx1 >= (double)tw ? (long)tw : (long)ceil(vx1));
        long viy = vy1 <= 1.0 ? 1 : (vy1 >= (double)th ? (long)th : (long)ceil(vy1));
        if (vix < x1 && (!has_sc || sc->x < vix)) x1 = vix;
        if (viy < y1 && (!has_sc || sc->y < viy)) y1 = viy;
    }
    *dw = MIN(tw, (NSUInteger)MAX(x1, 1));
    *dh = MIN(th, (NSUInteger)MAX(y1, 1));
}
// Far corner of the union of scissors (intersected with viewport for filled triangles) for the draws that can continue in the large-target pass being opened (see g_rp_aw).
// Returns 1 with (*pw, *ph) when the union fits within half the target, or 0 to leave the pass covering the whole target.
static int rpa_scan(NSUInteger tw, NSUInteger th, NSUInteger *pw, NSUInteger *ph) {
    int p0_tri = (g_fd_dw || g_fd_di) && S.poly.mode == NVN_POLYGON_MODE_FILL && !g_wl.on && rpa_tri_prim(g_fd_dw ? g_fd_dw->prim : g_fd_di->prim);
    NSUInteger w = 0, h = 0;
    rpa_draw_far(tw, th, R.has_sc, &R.sc, S.has_vp, S.vp[0], p0_tri, &w, &h);
    if (w * h * 2 > tw * th) return 0;
    if (g_rp.fsp_pass || !g_exec_next || g_ret_n > 8) { *pw = w; *ph = h; return 1; }
    op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n, .pass_multi = 1};
    memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    p_scissor sc = R.sc; int has_sc = R.has_sc;
    float vp[4]; memcpy(vp, S.vp[0], sizeof vp); int has_vp = S.has_vp;
    int poly_mode = S.poly.mode;
    int unb = 0, had_ub = 0;
    int can_cont = rtc_on(), can_unb = can_cont && unb_on(), can_sub = can_cont && (rtsub_on() || rt_sub_depth_on()) && !g_rp.sm_pass && !g_rp.fsp_pass && !g_nbcrt, can_ubd = ubd_on();
    const char *saved_diff = g_rt_diff;
    op_hdr hq; const void *aq;
    for (int guard = 0; guard < 32768; guard++) {
        int prev_rest = cur.rest_i;
        if (!op_next(&cur, NULL, &hq, &aq)) break;
        if (unb && (cur.rest_i != prev_rest || (!unb_keeps(hq.op) && !(hq.op == OP_BARRIER && unb_keeps_barrier(aq))))) break;
        switch (hq.op) {
            case OP_SCISSOR: sc = *(const p_scissor *)aq; has_sc = 1; break;
            case OP_VIEWPORTS: {
                const p_viewports *b = aq;
                if (b->first == 0 && b->n >= 1) { memcpy(vp, b->v[0], sizeof vp); has_vp = 1; }
                break;
            }
            case OP_BIND_STATE: {
                const p_bind_state *b = aq;
                if (b->kind == 4) { poly_st ps_; memcpy(&ps_, b->bytes, sizeof ps_); poly_mode = ps_.mode; }
                break;
            }
            case OP_MULTI_DRAW:
                if (had_ub) goto done;
                // fall through
            case OP_DRAW: case OP_DRAW_IDX: {
                int prim = hq.op == OP_DRAW ? ((const p_draw *)aq)->prim : hq.op == OP_DRAW_IDX ? ((const p_draw_idx *)aq)->prim : ((const p_multi_draw *)aq)->prim;
                NSUInteger dw = 0, dh = 0;
                rpa_draw_far(tw, th, has_sc, &sc, has_vp, vp, poly_mode == NVN_POLYGON_MODE_FILL && !g_wl.on && rpa_tri_prim(prim), &dw, &dh);
                if (dw > w) w = dw;
                if (dh > h) h = dh;
                if (w * h * 2 > tw * th) { g_rt_diff = saved_diff; return 0; }
                break;
            }
            case OP_SET_RT: {
                const p_set_rt *r = aq;
                int empty = !r->depth;
                for (int k = 0; k < r->n && k < 8; k++) if (r->color[k]) empty = 0;
                if (empty) { if (!can_unb) goto done; unb = 1; break; }
                unb = 0;
                const p_set_rt *cur_rt = g_rp.rt_sub ? &g_rp.rt_super : &R.rt;
                if (can_cont && (rt_same(cur_rt, r) || (can_sub && rt_prefix(cur_rt, r)))) break;
                int sl;
                if (g_rp.sm_pass && sm_rt_slice(&R.rt, r, &sl) && sl >= g_rp.sm_lo && sl <= g_rp.sm_hi) break;
                if (can_unb && !g_rp.sm_pass && !g_rp.fsp_pass) { unb = 1; break; }
                goto done;
            }
            case OP_UPDATE_UB: if (!can_ubd) goto done; had_ub = 1; break;
            case OP_COPY_B2B: {
                uint64_t cn = 0;
                if (hq.size >= 32) memcpy(&cn, (const uint8_t *)aq + 16, 8);
                if (!can_ubd || !cn || cn > UBQ_MAX) goto done;
                had_ub = 1;
                break;
            }
            case OP_BARRIER:
            case OP_REPORT_COUNTER: case OP_REPORT_VALUE: case OP_RESET_COUNTER:
            case OP_SIGNAL_EVENT: case OP_FENCE_SYNC: case OP_RENDER_COND:
            case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: case OP_COPY_STRIDE:
            case OP_TF_BIND: case OP_BIND_AS: case OP_BEGIN: break;
            default:
                if (!draw_binding_op(hq.op)) goto done;
                break;
        }
    }
done:
    g_rt_diff = saved_diff;
    *pw = w; *ph = h; return 1;
}
static int sh_splits_sub_rt(__unsafe_unretained NvShader *sh, int st, int fm, int narrow) {
    if (!sh) return 0;
    int handles = st <= 1 && fm;
    if (sh->rf.dyn || sh->rf.pool || (sh->rf.bindless && !handles)) return 1;
    for (int i = 0; i < sh->rf.nb; i++) {
        int k = sh->rf.b[i].kind;
        if (k == NVN_RB_GMEM || (!narrow && (k == NVN_RB_SBUFP || k == NVN_RB_SBUFU || k == NVN_RB_SBUFQ))) return 1;
        int res_u = narrow && handles && (k == NVN_RB_IMGU || k == NVN_RB_TBUFU);
        int res_a = narrow && handles && k == NVN_RB_TEXA;
        if (k == NVN_RB_TEXD || k == NVN_RB_TEXH || k == NVN_RB_TEXP || k == NVN_RB_IMGQ || k == NVN_RB_IMGP ||
            (!res_a && k == NVN_RB_TEXA) || (!res_u && (k == NVN_RB_IMGU || k == NVN_RB_TBUFU))) return 1;
        if (k == NVN_RB_TEXU && !handles) return 1;
    }
    return 0;
}
static int prog_splits_sub_rt(__unsafe_unretained NvProg *pr) {
    if (!pr) return 1;
    int fm = fb_mode(), narrow = rt_texu_on();
    for (int st = 0; st < 5; st++) if (sh_splits_sub_rt(pr->sh[st], st, fm, narrow)) return 1;
    return 0;
}
static int bst_splits_sub_rt(const prog_t *const bst[5]) {
    if (!bst[0] && !bst[4]) return 1;
    int fm = fb_mode(), narrow = rt_texu_on();
    const prog_t *last_p = NULL;
    __unsafe_unretained NvProg *last_np = nil;
    for (int st = 0; st < 5; st++) {
        const prog_t *p = bst[st];
        if (!p) continue;
        __unsafe_unretained NvProg *np = (p == last_p) ? last_np : (p->serial ? serial_get(p->serial) : nil);
        if (!np) return 1;
        last_p = p; last_np = np;
        if (sh_splits_sub_rt(np->sh[st], st, fm, narrow)) return 1;
    }
    return 0;
}
static void bst_apply_bind(const prog_t *bst[5], const p_bind_program *bp) {
    int sb = gfx_stage_bits(bp->stages);
    if (bp->prog && (sb & 1)) {
        __unsafe_unretained NvProg *np = bp->prog->serial ? serial_get(bp->prog->serial) : nil;
        uint8_t m = np ? np->stages : 0;
        if ((m & 0x1e) && !(m & (1u | PROG_ST_MESH | PROG_ST_UNKNOWN))) sb &= ~1;
    }
    for (int st = 0; st < 5; st++) if (sb >> st & 1) bst[st] = bp->prog;
}
// Bounded, zero-malloc lookahead when opening a color-only pass ([C]): if an upcoming OP_SET_RT binds
// the same color targets (or a leading prefix of them) plus a compatible depth target D (without clearing D
// first, and without the current draw sampling D or upcoming draws forcing a subset split), pre-attach D
// onto the new pass (MTLLoadActionLoad) so [C] and [C, D] stay in one render pass (DM_NVN_RT_SUB_DEPTH).
static int rt_depth_preattach_try(p_set_rt *out_super) {
    if (!rt_sub_depth_on() || !rtc_on() || !g_exec_next || g_ret_n > 8 || g_rp.rt_sub) return 0;
    if (g_fb_early_seq == g_draw_seq || g_fb_learn_seq == g_draw_seq) return 0;
    // Use the real bound program (including task/mesh/geometry stages before draw_() swaps in a raster stand-in).
    NvProg *cur_pr = S.prog ? prog_get(S.prog) : g_geo_program;
    if (!cur_pr || prog_splits_sub_rt(cur_pr)) return 0;
    const p_set_rt *cur = &R.rt;
    int nc = rt_ncolor(cur);
    if (nc < 1 || cur->depth) return 0;
    NSUInteger cw = 0, ch = 0; uint32_t csamp = 0;
    for (int k = 0; k < nc; k++) {
        const tex_t *t = cur->color[k];
        if (!t || rt_dup_slot(cur, k) || nvn_fmt_bc(t->d.format) || fmt_depth(t->d.format)) return 0;
        uint32_t lv = cur->has_cview[k] && cur->cview[k].set_levels ? cur->cview[k].base_level : 0, w = 0, h = 0;
        tex_lsize(t, lv, &w, &h, NULL);
        cw = cw ? MIN(cw, w) : w; ch = ch ? MIN(ch, h) : h;
        csamp = t->d.samples > 1 ? (uint32_t)t->d.samples : 1;
    }
    if (!cw || !ch) return 0;
    op_cursor op = {.p = g_exec_next, .ret_n = g_ret_n, .pass_multi = 1};
    memcpy(op.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    const prog_t *bst[5]; memcpy(bst, S.bst, sizeof bst);
    int sw_seen = prog_swrites(cur_pr);
    int draws = 0, unb = 0;
    int can_unb = unb_on(), can_ubd = ubd_on(), can_sub = rtsub_on();
    const char *saved_diff = g_rt_diff;
    op_hdr hq; const void *aq;
    const p_set_rt *found = NULL;
    for (int guard = 0; guard < 512; guard++) {
        int prev_rest = op.rest_i;
        if (!op_next(&op, NULL, &hq, &aq)) break;
        if (unb && (op.rest_i != prev_rest || !unb_keeps(hq.op))) break;
        switch (hq.op) {
            case OP_BIND_PROGRAM:
                bst_apply_bind(bst, aq);
                break;
            case OP_DRAW: case OP_DRAW_IDX: case OP_MULTI_DRAW:
                if (++draws > 32 || bst_splits_sub_rt(bst)) goto bail;
                break;
            case OP_SET_RT: {
                const p_set_rt *r = aq;
                int empty = !r->depth;
                for (int k = 0; k < r->n && k < 8; k++) if (r->color[k]) empty = 0;
                if (empty) { if (!can_unb) goto bail; unb = 1; break; }
                unb = 0;
                if (rt_same(cur, r)) break;
                if (!r->depth) goto bail;
                int nr = rt_ncolor(r);
                if (nr < 1 || nr > nc || (nr < nc && !can_sub)) goto bail;
                p_set_rt cx = *cur, rx = *r;
                cx.n = nr; for (int k = nr; k < 8; k++) { cx.color[k] = NULL; cx.has_cview[k] = 0; }
                rx.depth = NULL; rx.has_dview = 0;
                if (!rt_same(&cx, &rx)) goto bail;
                found = r;
                goto matched;
            }
            case OP_UPDATE_UB:
                if (!can_ubd) goto bail;
                break;
            case OP_COPY_B2B: {
                uint64_t cn = 0;
                if (hq.size >= 32) memcpy(&cn, (const uint8_t *)aq + 16, 8);
                if (!can_ubd || !cn || cn > UBQ_MAX) goto bail;
                break;
            }
            case OP_BARRIER: {
                int32_t bits = 0;
                if (hq.size >= 12) memcpy(&bits, aq, 4);
                if (sw_seen && ((sw_seen & ~1) || (bits & NVN_BARRIER_ORDER_INDIRECT_DATA_BIT)) &&
                    (bits & (NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT |
                             NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT | NVN_BARRIER_ORDER_INDIRECT_DATA_BIT))) goto bail;
                break;
            }
            case OP_SCISSOR: case OP_REPORT_COUNTER: case OP_REPORT_VALUE: case OP_RESET_COUNTER:
            case OP_SIGNAL_EVENT: case OP_FENCE_SYNC: case OP_RENDER_COND:
            case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: case OP_COPY_STRIDE:
            case OP_TF_BIND: case OP_BIND_AS: case OP_BEGIN: break;
            default:
                if (!draw_binding_op(hq.op)) goto bail;
                break;
        }
    }
bail:
    g_rt_diff = saved_diff;
    return 0;
matched:
    g_rt_diff = saved_diff;
    const tex_t *d = found->depth;
    if (!d || d->magic != MAGIC('T','E','X',0) || !d->serial || nvn_fmt_bc(d->d.format) || d->d.target == NVN_TEXTURE_TARGET_3D) return 0;
    if (found->has_dview && found->dview.set_layers && found->dview.nlayers > 1) return 0;
    uint32_t nf = found->has_dview && found->dview.set_format ? found->dview.format : d->d.format, pf = 0;
    if (!nvn_fmt_to_mtl((int)nf, &pf, NULL)) return 0;
    if (pf != MTLPixelFormatDepth16Unorm && pf != MTLPixelFormatDepth32Float &&
        pf != MTLPixelFormatDepth32Float_Stencil8 && pf != MTLPixelFormatStencil8 &&
        pf != MTLPixelFormatX32_Stencil8) return 0;
    uint32_t dlv = found->has_dview && found->dview.set_levels ? found->dview.base_level : 0, dw = 0, dh = 0;
    tex_lsize(d, dlv, &dw, &dh, NULL);
    uint32_t dsamp = d->d.samples > 1 ? (uint32_t)d->d.samples : 1;
    if (dw != cw || dh != ch || dsamp != csamp) return 0;
    for (int k = 0; k < nc; k++) if (cur->color[k] && tex_storage_overlap(d, cur->color[k])) return 0;
    if (g_nlc && lc_overlaps_tex(d)) return 0;
    // Confirm the [C, D] segment actually draws before clearing or switching targets,
    // and that its first draw will not immediately split on unknown/bindless handles.
    int saw_draw = 0;
    for (int guard = 0; guard < 128; guard++) {
        if (!op_next(&op, NULL, &hq, &aq)) break;
        if (hq.op == OP_BIND_PROGRAM) { bst_apply_bind(bst, aq); continue; }
        if (hq.op == OP_DRAW || hq.op == OP_DRAW_IDX || hq.op == OP_MULTI_DRAW) {
            if (bst_splits_sub_rt(bst)) return 0;
            saw_draw = 1; break;
        }
        if (hq.op == OP_UPDATE_UB) { if (!can_ubd) break; continue; }
        if (hq.op == OP_BARRIER || hq.op == OP_SCISSOR || hq.op == OP_REPORT_COUNTER || hq.op == OP_REPORT_VALUE ||
            hq.op == OP_RESET_COUNTER || hq.op == OP_SIGNAL_EVENT || hq.op == OP_FENCE_SYNC || hq.op == OP_RENDER_COND ||
            hq.op == OP_SET_TEX_POOL || hq.op == OP_SET_SAMP_POOL || hq.op == OP_COPY_STRIDE ||
            hq.op == OP_TF_BIND || hq.op == OP_BIND_AS || hq.op == OP_BEGIN || draw_binding_op(hq.op)) continue;
        break;
    }
    if (!saw_draw) return 0;
    // Refuse if the current draw (about to open this pass) samples or aliases D.
    p_set_rt keep = R.rt, x = {0};
    x.depth = d; x.has_dview = found->has_dview; x.dview = found->dview;
    R.rt = x; g_samples_fb_left = 2;
    int sampled = draw_samples_rt(cur_pr);
    g_samples_fb_left = 0; R.rt = keep;
    if (sampled) return 0;
    *out_super = *cur;
    out_super->depth = d; out_super->has_dview = found->has_dview; out_super->dview = found->dview;
    return 1;
}
static int sh_has_mem_write(__unsafe_unretained NvShader *sh) {
    if (!sh) return 0;
    if (sh->rf.route_b && sh->has_mem_w && sh->has_mem_w_sbro == sh->sb_ro) return sh->has_mem_w - 1;
    int w = 0;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        if (b->kind == NVN_RB_SBUFP && b->reg < 32 && (sh->sb_ro >> b->reg & 1)) continue;
        if (b->rw && (b->kind == NVN_RB_IMG || b->kind == NVN_RB_IMGU || b->kind == NVN_RB_IMGQ || b->kind == NVN_RB_IMGP ||
                      b->kind == NVN_RB_SBUFP || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ || b->kind == NVN_RB_GMEM))
            { w = 1; break; }
    }
    if (sh->rf.route_b) { sh->has_mem_w_sbro = sh->sb_ro; sh->has_mem_w = (uint8_t)(w + 1); }
    return w;
}
static uint32_t pass_draw_used_mask_shaders(__unsafe_unretained NvShader *vs, __unsafe_unretained NvShader *fs,
                                            const chmask_st *cm, const color_st *col,
                                            const ds_st *ds, const p_depth_bounds *dbnd,
                                            int rast_discard, uint32_t load_mask) {
    if (!vs) return 0;
    if (sh_has_mem_write(vs) || sh_has_mem_write(fs)) return load_mask;
    if (rast_discard) return 0;
    uint32_t used = 0;
    if (fs) {
        if (!fs->rf.color_known) used |= load_mask & 0xffu;
        else {
            for (int i = 0; i < 8; i++) {
                if (!(load_mask >> i & 1)) continue;
                uint32_t wm = (cm->mask >> (4 * i)) & 0xfu;
                if (fs->rf.omap_known) wm &= (fs->rf.omap >> (4 * i)) & 0xfu;
                if (((fs->rf.color_mask >> i & 1) || col->logic_op != NVN_LOGIC_OP_COPY) && wm) used |= 1u << i;
            }
        }
        if (fs->rf.writes_depth) used |= load_mask & (1u << 8);
    }
    if ((ds->dt && (ds->df != NVN_DEPTH_FUNC_ALWAYS || ds->dw)) || dbnd_reads_depth(dbnd)) used |= load_mask & (1u << 8);
    if (ds->st) used |= load_mask & (1u << 9);
    return used;
}
static uint32_t pf_chan_bits(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatA8Unorm: return 8u;
        case MTLPixelFormatR8Unorm: case MTLPixelFormatR8Unorm_sRGB: case MTLPixelFormatR8Snorm: case MTLPixelFormatR8Uint: case MTLPixelFormatR8Sint:
        case MTLPixelFormatR16Unorm: case MTLPixelFormatR16Snorm: case MTLPixelFormatR16Uint: case MTLPixelFormatR16Sint: case MTLPixelFormatR16Float:
        case MTLPixelFormatR32Uint: case MTLPixelFormatR32Sint: case MTLPixelFormatR32Float:
            return 1u;
        case MTLPixelFormatRG8Unorm: case MTLPixelFormatRG8Unorm_sRGB: case MTLPixelFormatRG8Snorm: case MTLPixelFormatRG8Uint: case MTLPixelFormatRG8Sint:
        case MTLPixelFormatRG16Unorm: case MTLPixelFormatRG16Snorm: case MTLPixelFormatRG16Uint: case MTLPixelFormatRG16Sint: case MTLPixelFormatRG16Float:
        case MTLPixelFormatRG32Uint: case MTLPixelFormatRG32Sint: case MTLPixelFormatRG32Float:
            return 3u;
        case MTLPixelFormatRG11B10Float: case MTLPixelFormatRGB9E5Float:
            return 7u;
        default:
            return 0xfu;
    }
}
static int fd_read_ubo_f32(int reg, uint16_t off, float *out) {
    if ((unsigned)reg >= 16) return 0;
    const p_bind_buf *u = &S.ubo[0][reg];
    if (!u->addr || (uint64_t)off + 4 > u->size || u->addr > UINT64_MAX - (uint64_t)off - 4) return 0;
    uint64_t a = u->addr + off;
    if (g_nubd && ubd_hits(a, a + 4)) {
        if (!ubd_covers(a, a + 4)) return 0;
        ubd_read(a, 4, out);
        return 1;
    }
    int pe = pend_last(a, 4);
    if (pe == -2) return 0;
    if (pe >= 0) {
        int kind;
        return pend_read_at(pe, a, 4, out, &kind);
    }
    if (g_sbw_over || sbw_hits(a, a + 4) || hw_sub_hits(a, a + 4)) return 0;
    if (g_ubq_cur_tab && mtl_ub_snap_mode() >= 2 && u->size <= UBQ_MAX) {
        ubq_slot *qs = ubq_find_clean(u->addr, (uint64_t)off + 4);
        if (qs) { memcpy(out, qs->cpu + off, 4); return 1; }
    }
    if (gw_live(a, a + 4) || nvn_sparse_read_alias(a, a + 4)) return 0;
    void *mb; uint64_t mo;
    if (!mtl_addr(a, 4, &mb, &mo) || !nvn_host_readable(a, 4)) return 0;
    const uint8_t *src = [(__bridge id<MTLBuffer>)mb contents];
    if (!src) return 0;
    memcpy(out, src + mo, 4);
    return 1;
}
static int fd_decode_vattr_f4(int fmt, const uint8_t *p, float o[4]) {
    int ib, is;
    if (fmt == 0x2E) { memcpy(o, p, 16); return 1; }
    if (vconv_ncomp(fmt) || vconv_i2f(fmt, &ib, &is)) { vconv_elem(fmt, p, o); return 1; }
    return 0;
}
static int fd_tri_visible(double x0, double y0, double x1, double y1, double x2, double y2, int yflip, double *out_area2) {
    double area2 = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0);
    if (!isfinite(area2) || fabs(area2) < 1e-4) return 0;
    if (S.poly.cull == NVN_FACE_FRONT || S.poly.cull == NVN_FACE_BACK) {
        int tri_ccw_fb = (area2 > 0.0) ^ yflip;
        int front_ccw = (S.poly.front == NVN_FRONT_FACE_CCW) != g_queue_origin_ll;
        int is_front = tri_ccw_fb == front_ccw;
        if ((S.poly.cull == NVN_FACE_FRONT && is_front) || (S.poly.cull == NVN_FACE_BACK && !is_front)) return 0;
    }
    if (out_area2) *out_area2 = area2;
    return 1;
}
static int fd_tri_covers_ndc(double x0, double y0, double x1, double y1, double x2, double y2, double area2) {
    if (fabs(area2) < 8.0 - 1e-4) return 0;
    double sgn = area2 > 0.0 ? 1.0 : -1.0;
    static const double c[4][2] = {{-1.0, -1.0}, {1.0, -1.0}, {1.0, 1.0}, {-1.0, 1.0}};
    for (int k = 0; k < 4; k++) {
        double cx = c[k][0], cy = c[k][1];
        if (((x1 - x0) * (cy - y0) - (y1 - y0) * (cx - x0)) * sgn < -1e-5 ||
            ((x2 - x1) * (cy - y1) - (y2 - y1) * (cx - x1)) * sgn < -1e-5 ||
            ((x0 - x2) * (cy - y2) - (y0 - y2) * (cx - x2)) * sgn < -1e-5)
            return 0;
    }
    return 1;
}
static int fd_quad_covers_ndc(const double t0[3][2], const double t1[3][2], int yflip) {
    if (!fd_tri_visible(t0[0][0], t0[0][1], t0[1][0], t0[1][1], t0[2][0], t0[2][1], yflip, NULL) ||
        !fd_tri_visible(t1[0][0], t1[0][1], t1[1][0], t1[1][1], t1[2][0], t1[2][1], yflip, NULL))
        return 0;
    int m0[3] = {-1, -1, -1}, m1[3] = {-1, -1, -1}, shared = 0;
    for (int i = 0; i < 3; i++) {
        for (int j = 0; j < 3; j++) {
            if (m1[j] >= 0) continue;
            if (fabs(t0[i][0] - t1[j][0]) < 1e-6 && fabs(t0[i][1] - t1[j][1]) < 1e-6) {
                m0[i] = j; m1[j] = i; shared++; break;
            }
        }
    }
    if (shared != 2) return 0;
    int ia = -1, ib = -1, ic = -1, id = -1;
    for (int i = 0; i < 3; i++) {
        if (m0[i] >= 0) { if (ia < 0) ia = i; else ib = i; }
        else ic = i;
    }
    for (int j = 0; j < 3; j++) if (m1[j] < 0) id = j;
    if (ia < 0 || ib < 0 || ic < 0 || id < 0) return 0;
    double q[4][2] = {
        {t0[ia][0], t0[ia][1]}, {t0[ic][0], t0[ic][1]},
        {t0[ib][0], t0[ib][1]}, {t1[id][0], t1[id][1]},
    };
    double e0 = (q[1][0] - q[0][0]) * (q[2][1] - q[1][1]) - (q[1][1] - q[0][1]) * (q[2][0] - q[1][0]);
    if (!isfinite(e0) || fabs(e0) < 1e-4) return 0;
    double sgn = e0 > 0.0 ? 1.0 : -1.0;
    for (int i = 0; i < 4; i++) {
        int j = (i + 1) & 3, k = (i + 2) & 3;
        double cross = (q[j][0] - q[i][0]) * (q[k][1] - q[j][1]) - (q[j][1] - q[i][1]) * (q[k][0] - q[j][0]);
        if (cross * sgn <= 1e-4) return 0;
    }
    static const double c[4][2] = {{-1.0, -1.0}, {1.0, -1.0}, {1.0, 1.0}, {-1.0, 1.0}};
    for (int k = 0; k < 4; k++) {
        double cx = c[k][0], cy = c[k][1];
        for (int i = 0; i < 4; i++) {
            int j = (i + 1) & 3;
            if (((q[j][0] - q[i][0]) * (cy - q[i][1]) - (q[j][1] - q[i][1]) * (cx - q[i][0])) * sgn < -1e-5)
                return 0;
        }
    }
    return 1;
}
static int fd_pos_expr_covers(NvShader *vs, const p_draw *dw, const p_draw_idx *di, int yflip) {
    const nvn_pos_expr *pe = vs->rf.pos_expr;
    if (!pe) return 0;
    int prim = dw ? dw->prim : di->prim;
    int count = dw ? dw->count : di->count;
    int is_tri = (prim == NVN_DRAW_PRIMITIVE_TRIANGLES && (count == 3 || count == 6));
    int is_strip = (prim == NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP && (count == 3 || count == 4));
    if (!is_tri && !is_strip) return 0;
    uint32_t vidx[6];
    if (dw) {
        if (dw->ind || dw->mdi_cnt || dw->instances < 1 || dw->first < 0) return 0;
        for (int k = 0; k < count; k++) vidx[k] = (uint32_t)dw->first + (uint32_t)k;
    } else {
        if (di->ind || di->mdi_cnt || di->instances < 1) return 0;
        const uint8_t *ib = index_cpu_view(di);
        if (!ib) return 0;
        int isz = 1 << di->itype;
        int chk_rst = S.restart.on && (uint64_t)S.restart.index < (1ull << (8u * (unsigned)isz));
        for (int k = 0; k < count; k++) {
            uint32_t raw = isz == 1 ? ib[k] : isz == 2 ? ((const uint16_t *)(const void *)ib)[k] : ((const uint32_t *)(const void *)ib)[k];
            if (chk_rst && raw == S.restart.index) return 0;
            int64_t vi = (int64_t)raw + di->base_vertex;
            if (vi < 0 || vi > UINT32_MAX) return 0;
            vidx[k] = (uint32_t)vi;
        }
    }
    uint8_t a = pe->attr;
    if (a >= S.nattr || !S.attr[a].fmt) return 0;
    int st = S.attr[a].stream, fmt = S.attr[a].fmt;
    if ((unsigned)st >= 16 || S.stream[st].divisor != 0 || !S.vbuf[st].address) return 0;
    int eb = vattr_bytes(fmt), ib_ = 0, is_ = 0;
    if (eb <= 0 || (fmt != 0x2E && !vconv_ncomp(fmt) && !vconv_i2f(fmt, &ib_, &is_))) return 0;
    uint64_t offs[6], min_off = UINT64_MAX, max_end = 0;
    uint64_t stride = S.stream[st].stride, aoff = S.attr[a].offset, vsize = S.vbuf[st].size;
    for (int k = 0; k < count; k++) {
        uint64_t off = (uint64_t)vidx[k] * stride + aoff;
        if (off < aoff || off > vsize || (uint64_t)eb > vsize - off) return 0;
        offs[k] = off;
        if (off < min_off) min_off = off;
        if (off + (uint64_t)eb > max_end) max_end = off + (uint64_t)eb;
    }
    if (max_end <= min_off || max_end - min_off > 65536 || S.vbuf[st].address > UINT64_MAX - max_end) return 0;
    uint64_t vlo = S.vbuf[st].address + min_off, vhi = S.vbuf[st].address + max_end, vlen = vhi - vlo;
    if (nvn_sparse_read_alias(vlo, vhi) || pend_hits(vlo, vlen) || g_sbw_over || sbw_hits(vlo, vhi) || hw_sub_hits(vlo, vhi) || gw_live(vlo, vhi)) return 0;
    void *mb; uint64_t mo;
    if (!mtl_addr(vlo, vlen, &mb, &mo) || !nvn_host_readable(vlo, vlen)) return 0;
    const uint8_t *vsrc = [(__bridge id<MTLBuffer>)mb contents];
    if (!vsrc) return 0;
    vsrc += mo;
    // Resolve each referenced UBO slot's accessed range once instead of repeating hazard/pool lookups per element.
    uint32_t u_min[16], u_max[16], u_boff[16] = {0};
    uint16_t u_mask = 0;
    for (int c = 0; c < 4; c++) {
        for (int j = 0; j < pe->nops[c]; j++) {
            const nvn_pe_op *op = &pe->ops[c][j];
            if (op->op != NVN_PE_UBO) continue;
            if ((unsigned)op->reg >= 16) return 0;
            uint32_t lo = op->off, hi = lo + 4;
            if (hi < lo) return 0;
            if (!(u_mask >> op->reg & 1u)) { u_mask |= (uint16_t)(1u << op->reg); u_min[op->reg] = lo; u_max[op->reg] = hi; }
            else { if (lo < u_min[op->reg]) u_min[op->reg] = lo; if (hi > u_max[op->reg]) u_max[op->reg] = hi; }
        }
    }
    const uint8_t *u_base[16] = {0};
    for (unsigned m = u_mask; m; m &= m - 1) {
        int r = __builtin_ctz(m);
        const p_bind_buf *u = &S.ubo[0][r];
        uint64_t lo = u_min[r], hi = u_max[r], len = hi - lo;
        if (!u->addr || hi > u->size || u->addr > UINT64_MAX - hi) return 0;
        uint64_t a = u->addr + lo;
        if (g_nubd && ubd_hits(a, a + len)) continue;
        int pe_idx = pend_last(a, len);
        if (pe_idx == -2) return 0;
        if (pe_idx >= 0) continue;
        if (g_sbw_over || sbw_hits(a, a + len) || hw_sub_hits(a, a + len)) return 0;
        if (g_ubq_cur_tab && mtl_ub_snap_mode() >= 2 && u->size <= UBQ_MAX) {
            ubq_slot *qs = ubq_find_clean(u->addr, hi);
            if (qs) { u_base[r] = qs->cpu; u_boff[r] = 0; continue; }
        }
        if (gw_live(a, a + len) || nvn_sparse_read_alias(a, a + len)) return 0;
        void *mb; uint64_t mo;
        if (!mtl_addr(a, len, &mb, &mo) || !nvn_host_readable(a, len)) return 0;
        const uint8_t *src = [(__bridge id<MTLBuffer>)mb contents];
        if (!src) return 0;
        u_base[r] = src + mo; u_boff[r] = (uint32_t)lo;
    }
    float uvals[4][NVN_PE_MAX_OPS];
    for (int c = 0; c < 4; c++) {
        for (int j = 0; j < pe->nops[c]; j++) {
            const nvn_pe_op *op = &pe->ops[c][j];
            if (op->op == NVN_PE_UBO) {
                if (u_base[op->reg]) memcpy(&uvals[c][j], u_base[op->reg] + (op->off - u_boff[op->reg]), 4);
                else if (!fd_read_ubo_f32(op->reg, op->off, &uvals[c][j])) return 0;
            }
        }
    }
    double ndc[6][2];
    for (int k = 0; k < count; k++) {
        float av[4], pos[4];
        if (!fd_decode_vattr_f4(fmt, vsrc + (offs[k] - min_off), av)) return 0;
        for (int c = 0; c < 4; c++) {
            float stk[8]; int sp = 0;
            for (int j = 0; j < pe->nops[c]; j++) {
                const nvn_pe_op *op = &pe->ops[c][j];
                switch (op->op) {
                    case NVN_PE_CONST: stk[sp++] = op->val; break;
                    case NVN_PE_ATTR:  stk[sp++] = av[op->reg]; break;
                    case NVN_PE_UBO:   stk[sp++] = uvals[c][j]; break;
                    case NVN_PE_NEG:   stk[sp - 1] = -stk[sp - 1]; break;
                    case NVN_PE_ADD:   stk[sp - 2] = stk[sp - 2] + stk[sp - 1]; sp--; break;
                    case NVN_PE_SUB:   stk[sp - 2] = stk[sp - 2] - stk[sp - 1]; sp--; break;
                    case NVN_PE_MUL:   stk[sp - 2] = stk[sp - 2] * stk[sp - 1]; sp--; break;
                    case NVN_PE_FMA:   stk[sp - 3] = fmaf(stk[sp - 3], stk[sp - 2], stk[sp - 1]); sp -= 2; break;
                    default: return 0;
                }
            }
            pos[c] = stk[0];
        }
        if (!vs->depth_zero && pe->z_remap) pos[2] = fmaf(pos[2], 0.5f, pos[3] * 0.5f);
        if (!isfinite(pos[0]) || !isfinite(pos[1]) || !isfinite(pos[2]) || !isfinite(pos[3]) || pos[3] <= 0.0f) return 0;
        double w = (double)pos[3];
        ndc[k][0] = (double)pos[0] / w;
        ndc[k][1] = (double)pos[1] / w;
        double nz = (double)pos[2] / w;
        if (!S.depth_clamp && !(nz >= 0.0 && nz <= 1.0)) return 0;
    }
    if ((prim == NVN_DRAW_PRIMITIVE_TRIANGLES || prim == NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP) && count == 3) {
        double area2 = 0.0;
        return fd_tri_visible(ndc[0][0], ndc[0][1], ndc[1][0], ndc[1][1], ndc[2][0], ndc[2][1], yflip, &area2) &&
               fd_tri_covers_ndc(ndc[0][0], ndc[0][1], ndc[1][0], ndc[1][1], ndc[2][0], ndc[2][1], area2);
    }
    if (prim == NVN_DRAW_PRIMITIVE_TRIANGLES && count == 6) {
        double t0[3][2] = {{ndc[0][0], ndc[0][1]}, {ndc[1][0], ndc[1][1]}, {ndc[2][0], ndc[2][1]}};
        double t1[3][2] = {{ndc[3][0], ndc[3][1]}, {ndc[4][0], ndc[4][1]}, {ndc[5][0], ndc[5][1]}};
        return fd_quad_covers_ndc(t0, t1, yflip);
    }
    double t0[3][2] = {{ndc[0][0], ndc[0][1]}, {ndc[1][0], ndc[1][1]}, {ndc[2][0], ndc[2][1]}};
    double t1[3][2] = {{ndc[2][0], ndc[2][1]}, {ndc[1][0], ndc[1][1]}, {ndc[3][0], ndc[3][1]}};
    return fd_quad_covers_ndc(t0, t1, yflip);
}
static uint32_t pass_first_draw_cover_mask(MTL4RenderPassDescriptor *pd, uint32_t load_mask) {
    if (!load_mask || (!g_fd_dw && !g_fd_di) || (g_fd_dw && g_fd_di) || !g_fd_pr || g_rc_skip || g_fb_n || g_fb_early_seq == g_draw_seq ||
        g_fb_learn_seq == g_draw_seq || g_geo_program || g_mtk.on || g_geo_mesh.on || g_pvm.on || g_wl.on || S.tf_on)
        return 0;
    NvProg *pr = g_fd_pr;
    if (pr->sh[2] || pr->sh[3] || pr->sh[4]) return 0;
    NvShader *vs = pr->sh[0], *fs = pr->sh[1];
    if (!vs || !vs->fn) return 0;
    if (fs) {
        if (!fs->fn || fs->rf.may_discard || fs->rf.writes_smask) return 0;
        if (!fs->rf.color_known) load_mask &= ~0xffu;
    } else {
        load_mask &= ~0xffu;
    }
    if (!load_mask) return 0;
    if (S.rast_discard || S.ms.a2c || S.poly.mode != NVN_POLYGON_MODE_FILL || atest_on() || lop_on()) return 0;
    if (R.rt.depth && ((S.ds.dt && S.ds.df != NVN_DEPTH_FUNC_ALWAYS) || S.ds.st || dbnd_reads_depth(&S.dbnd))) return 0;
    if (S.poly.cull == NVN_FACE_FRONT_AND_BACK) return 0;
    int use_fs_tri = (vs->rf.fs_tri & 1u) && vs->rf.nv == 0 && g_fd_dw && !g_fd_dw->ind && !g_fd_dw->mdi_cnt &&
                     (g_fd_dw->prim == NVN_DRAW_PRIMITIVE_TRIANGLES || g_fd_dw->prim == NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP) &&
                     g_fd_dw->first == 0 && g_fd_dw->count == 3 && g_fd_dw->instances >= 1;
    int use_pos_expr = !use_fs_tri && vs->rf.pos_expr != NULL;
    if (!use_fs_tri && !use_pos_expr) return 0;
    if (use_pos_expr) {
        int prim = g_fd_dw ? g_fd_dw->prim : g_fd_di->prim;
        int count = g_fd_dw ? g_fd_dw->count : g_fd_di->count;
        if (!((prim == NVN_DRAW_PRIMITIVE_TRIANGLES && (count == 3 || count == 6)) ||
              (prim == NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP && (count == 3 || count == 4))))
            return 0;
    }
    NSUInteger tw = 0, th = 0;
    for (int i = 0; i < R.rt.n && i < 8; i++) {
        if (!(load_mask >> i & 1)) continue;
        MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
        if (!c.texture) continue;
        NSUInteger cw = mip_extent(c.texture.width, c.level), ch = mip_extent(c.texture.height, c.level);
        if (!tw || cw < tw) tw = cw;
        if (!th || ch < th) th = ch;
    }
    if (pd.depthAttachment.texture) {
        NSUInteger dw_ = mip_extent(pd.depthAttachment.texture.width, pd.depthAttachment.level), dh_ = mip_extent(pd.depthAttachment.texture.height, pd.depthAttachment.level);
        if (!tw || dw_ < tw) tw = dw_;
        if (!th || dh_ < th) th = dh_;
    }
    if (!tw || !th) return 0;
    // Check whether the first draw can actually overwrite any loaded attachment before paying for viewport, UBO, and vertex-buffer evaluation.
    uint32_t cover = 0;
    if (fs) {
        for (int i = 0; i < R.rt.n && i < 8; i++) {
            if (!(load_mask >> i & 1)) continue;
            MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
            id<MTLTexture> t = c.texture;
            if (!t || t.sampleCount != 1 || t.textureType == MTLTextureType3D) continue;
            if (mip_extent(t.width, c.level) > tw || mip_extent(t.height, c.level) > th) continue;
            if (!(fs->rf.color_mask >> i & 1)) continue;
            uint32_t pfb = pf_chan_bits(t.pixelFormat);
            if ((S.color.blend_en >> i & 1) || (pfb & ~((S.chmask.mask >> (4 * i)) & 0xfu))) continue;
            if (fs->rf.omap_known && (pfb & ~(fs->rf.omap >> (4 * i)))) continue;
            cover |= 1u << i;
        }
    }
    if (load_mask & (1u << 8)) {
        id<MTLTexture> dt = pd.depthAttachment.texture;
        if (dt && dt.sampleCount == 1 && dt.textureType != MTLTextureType3D &&
            mip_extent(dt.width, pd.depthAttachment.level) <= tw &&
            mip_extent(dt.height, pd.depthAttachment.level) <= th &&
            S.ds.dt && S.ds.dw && S.ds.df == NVN_DEPTH_FUNC_ALWAYS && !S.ds.st && !dbnd_reads_depth(&S.dbnd))
            cover |= 1u << 8;
    }
    if (!cover) return 0;
    MTLViewport v = S.has_vp ? (MTLViewport){S.vp[0][0], S.vp[0][1], S.vp[0][2], S.vp[0][3], S.dr[0], S.dr[1]} : (MTLViewport){0, 0, (double)tw, (double)th, 0, 1};
    int vp_oll = vp_origin_ll();
    if (vp_oll) { v.originY += v.height; v.height = -v.height; }
    uint32_t sw; memcpy(&sw, S.vp_sw[0], 4);
    if (sw == (1u << 8)) { v.originY += v.height; v.height = -v.height; }
    else if (sw) return 0;
    double vx0 = v.width >= 0 ? v.originX : v.originX + v.width, vx1 = v.width >= 0 ? v.originX + v.width : v.originX;
    double vy0 = v.height >= 0 ? v.originY : v.originY + v.height, vy1 = v.height >= 0 ? v.originY + v.height : v.originY;
    if (vx0 > 0.0 || vy0 > 0.0 || vx1 < (double)tw || vy1 < (double)th) return 0;
    if (R.has_sc && (R.sc.x > 0 || R.sc.y > 0 || (long)R.sc.x + R.sc.w < (long)tw || (long)R.sc.y + R.sc.h < (long)th)) return 0;
    int yflip = (v.width * v.height) < 0.0;
    if (use_fs_tri) {
        if (vs->rf.fs_tri_z_ubo & 1u) {
            float zv = 0.0f;
            if (!fd_read_ubo_f32(vs->rf.fs_tri_z_slot, vs->rf.fs_tri_z_off, &zv) || !isfinite(zv)) return 0;
            if (!vs->depth_zero && (vs->rf.fs_tri_z_ubo & 2u)) zv = fmaf(zv, 0.5f, vs->rf.fs_tri_z_w * 0.5f);
            double nz = (double)zv / (double)vs->rf.fs_tri_z_w;
            if (!S.depth_clamp && !(nz >= 0.0 && nz <= 1.0)) return 0;
        } else if (!S.depth_clamp && !(vs->rf.fs_tri & (vs->depth_zero ? 8u : 4u))) {
            return 0;
        }
        if (S.poly.cull == NVN_FACE_FRONT || S.poly.cull == NVN_FACE_BACK) {
            int tri_ccw_fb = ((vs->rf.fs_tri >> 1) & 1) ^ yflip;
            int front_ccw = (S.poly.front == NVN_FRONT_FACE_CCW) != g_queue_origin_ll;
            int is_front = tri_ccw_fb == front_ccw;
            if ((S.poly.cull == NVN_FACE_FRONT && is_front) || (S.poly.cull == NVN_FACE_BACK && !is_front)) return 0;
        }
    } else if (!fd_pos_expr_covers(vs, g_fd_dw, g_fd_di, yflip)) {
        return 0;
    }
    return cover;
}
// Bounded, zero-malloc scan of the pass about to open: returns the subset of load_mask (bits 0..7 color, 8 depth, 9 stencil)
// that no draw in this pass reads or writes, so those attachments can take MTLLoadActionDontCare (pairing with sd_finish's
// MTLStoreActionDontCare to avoid DRAM tile traffic while keeping attachment formats and PSOs identical).
// Accurate within the current command list (scanning past ops that can no-op and comparing leading target prefixes by targets
// alone), and backed by g_rp.unused_dc so a later draw or mid-pass clear from a coalesced submission splits the pass cleanly.
typedef struct { uint64_t ser; __strong NvProg *p; } pulm_pc_ent;
static inline void *pulm_prog_ref(const prog_t *pr, pulm_pc_ent pc[16]) {
    uint64_t s = pr->serial;
    if (!s) return NULL;
    uint32_t i = (uint32_t)((s * 11400714819323198485ull) >> 60);
    if (pc[i].ser != s) { pc[i].ser = s; pc[i].p = serial_get(s); }
    return (__bridge void *)pc[i].p;
}
#define pulm_prog(pr, pc) ((__bridge NvProg *)pulm_prog_ref((pr), (pc)))
static uint32_t pass_draw_used_mask_cached(const prog_t *const bst[5], const chmask_st *cm, const color_st *col,
                                           const ds_st *ds, const p_depth_bounds *dbnd, int rast_discard,
                                           uint32_t load_mask, pulm_pc_ent pc[16]) {
    // Games commonly bind VS+FS programs with ALL_GRAPHICS_BITS (0x1f / 0xdf / 0xff), placing the
    // same prog_t in bst[2..4] even though it carries no tessellation, geometry, task, or mesh stage.
    // Check the resolved NvProg's actual stages rather than bailing on non-NULL bst[2..4] pointers.
    if (!bst[0]) {
        if (bst[4]) {
            __unsafe_unretained NvProg *p4 = pulm_prog(bst[4], pc);
            if (!p4 || p4->sh[4] || (p4->stages & (PROG_ST_MESH | (1u << 4) | PROG_ST_UNKNOWN))) return load_mask;
        }
        return 0;
    }
    uint64_t s0 = bst[0]->serial;
    __unsafe_unretained NvProg *p0 = pulm_prog(bst[0], pc);
    if (!p0 || (p0->stages & (PROG_ST_UNKNOWN | PROG_ST_MESH))) return load_mask;
    for (int st = 2; st < 5; st++) {
        if (!bst[st]) continue;
        __unsafe_unretained NvProg *pst = (bst[st] == bst[0] || bst[st]->serial == s0) ? p0 : pulm_prog(bst[st], pc);
        if (!pst || pst->sh[st] || (pst->stages & ((1u << st) | PROG_ST_UNKNOWN | (st == 4 ? PROG_ST_MESH : 0u)))) return load_mask;
    }
    __unsafe_unretained NvShader *vs = p0->sh[0];
    if (!vs) return 0;
    __unsafe_unretained NvProg *p1 = nil;
    if (bst[1]) {
        p1 = (bst[1] == bst[0] || bst[1]->serial == s0) ? p0 : pulm_prog(bst[1], pc);
        if (!p1 || (p1->stages & PROG_ST_UNKNOWN)) return load_mask;
    }
    __unsafe_unretained NvShader *fs = p1 ? p1->sh[1] : nil;
    return pass_draw_used_mask_shaders(vs, fs, cm, col, ds, dbnd, rast_discard, load_mask);
}
static uint32_t pass_unused_load_mask(uint32_t load_mask) {
    if (g_fb_n || g_fb_early_seq == g_draw_seq || g_fb_learn_seq == g_draw_seq ||
        !g_exec_next || g_ret_n > 8 || g_geo_program || g_mtk.on || g_geo_mesh.on || g_pvm.on || g_wl.on)
        return 0;
    const prog_t *bst[5]; memcpy(bst, S.bst, sizeof bst);
    chmask_st cm = S.chmask; color_st col = S.color; ds_st ds = S.ds; p_depth_bounds dbnd = S.dbnd;
    int rast_discard = S.rast_discard;
    pulm_pc_ent pc[16] = {{0}};
    uint32_t used = pass_draw_used_mask_cached(bst, &cm, &col, &ds, &dbnd, rast_discard, load_mask, pc);
    if (used == load_mask) return 0;
    const p_set_rt *cur = &R.rt;
    op_cursor op = {.p = g_exec_next, .ret_n = g_ret_n, .pass_multi = 1};
    memcpy(op.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    int can_unb = unb_on(), can_cont = rtc_on(), can_sub = rtsub_on() || rt_sub_depth_on();
    int unb = 0, draws = 0, dirty = 0;
    p_scissor sc = R.sc; int has_sc = R.has_sc;
    int rc_skip = g_rc_skip;
    uint32_t active_mask = 0x3ffu;
    const char *saved_diff = g_rt_diff;
    const uint8_t *q; op_hdr hq; const void *aq;
    for (int guard = 0; guard < 16384; guard++) {
        int prev_rest = op.rest_i;
        if (!op_next(&op, &q, &hq, &aq)) {
            if (op.bad) goto bail;
            goto ends;
        }
        if (unb && (op.rest_i != prev_rest || (!unb_keeps(hq.op) && !(hq.op == OP_BARRIER && unb_keeps_barrier(aq))))) goto ends;
        switch (hq.op) {
            case OP_BIND_PROGRAM:
                bst_apply_bind(bst, aq); dirty = 1;
                break;
            case OP_BIND_STATE: {
                const p_bind_state *b = aq;
                if (b->kind == 1) { memcpy(&col, b->bytes, sizeof col); dirty = 1; }
                else if (b->kind == 2) { memcpy(&cm, b->bytes, sizeof cm); dirty = 1; }
                else if (b->kind == 5) { memcpy(&ds, b->bytes, sizeof ds); dirty = 1; }
                break;
            }
            case OP_DEPTH_BOUNDS:
                dbnd = *(const p_depth_bounds *)aq; dirty = 1;
                break;
            case OP_RAST_DISCARD:
                rast_discard = ((const p_rast_discard *)aq)->on; dirty = 1;
                break;
            case OP_DRAW: {
                const p_draw *dw = aq;
                if (DM_IS_MESH_TASKS(dw->prim) || ++draws > 1024) goto bail;
                if (dirty) {
                    used |= pass_draw_used_mask_cached(bst, &cm, &col, &ds, &dbnd, rast_discard, load_mask & active_mask, pc);
                    dirty = 0;
                    if (used == load_mask) goto bail;
                }
                break;
            }
            case OP_DRAW_IDX: case OP_MULTI_DRAW:
                if (++draws > 1024) goto bail;
                if (dirty) {
                    used |= pass_draw_used_mask_cached(bst, &cm, &col, &ds, &dbnd, rast_discard, load_mask & active_mask, pc);
                    dirty = 0;
                    if (used == load_mask) goto bail;
                }
                break;
            case OP_SET_RT: {
                const p_set_rt *r = aq;
                int empty = !r->depth;
                for (int k = 0; k < r->n && k < 8; k++) if (r->color[k]) empty = 0;
                if (empty) { if (!can_unb) goto ends; unb = 1; break; }
                unb = 0;
                if (can_cont && rt_same(cur, r)) { if (active_mask != 0x3ffu) { active_mask = 0x3ffu; dirty = 1; } break; }
                if (can_cont && can_sub && rt_leads(cur, r)) {
                    uint32_t am = r->depth ? 0x300u : 0u;
                    for (int k = 0; k < r->n && k < 8; k++) if (r->color[k]) am |= 1u << k;
                    if (am != active_mask) { active_mask = am; dirty = 1; }
                    break;
                }
                if (can_unb) { unb = 1; break; }
                goto ends;
            }
            case OP_DISPATCH:
                if (csh_has(q) || dispatch_empty(aq)) break;
                goto ends;
            case OP_COPY_B2T:
                if (!((const p_copy_b2t *)aq)->tex) break;
                goto ends;
            case OP_COPY_T2T:
                if (!((const p_copy_t2t *)aq)->src || !((const p_copy_t2t *)aq)->dst) break;
                goto ends;
            case OP_CLEAR_BUF:
                if (!((const p_clear_buf *)aq)->size) break;
                goto ends;
            case OP_COPY_T2B: case OP_CLEAR_TEX: case OP_DLSS:
                goto ends;
            // These can do nothing (switched off, empty, no-op relocate) and leave the pass open
            case OP_DRAW_TEX: case OP_AS_BUILD: case OP_AS_COPY: case OP_RT_DISPATCH:
                break;
            case OP_SCISSOR:
                sc = *(const p_scissor *)aq; has_sc = 1;
                break;
            case OP_RENDER_COND: {
                const p_render_cond *rc = aq;
                rc_skip = rc->mode == 2 ? 0 : 1;   // mode 3 skips; modes 0/1 are conditional and may skip OP_CLEAR_DS
                break;
            }
            case OP_CLEAR_DS: {
                // When conditional rendering is inactive, a full-scissor depth/stencil clear with an all-or-none stencil mask
                // always calls rp_end() in mtl_exec and moves the clear to the next pass without touching this pass's depth/stencil.
                if (rc_skip) goto bail;
                const p_clear_ds *c = aq;
                unsigned sm = (unsigned)c->stencil_mask & 0xffu;
                const tex_t *dt = (active_mask & 0x300u) ? cur->depth : NULL;
                if (!dt) goto ends;
                if (sm && sm != 0xffu) goto bail;
                if (has_sc) {
                    NSUInteger lv = cur->has_dview && cur->dview.set_levels ? cur->dview.base_level : 0;
                    uint32_t dw = 0, dh = 0; tex_lsize(dt, (unsigned)MIN(lv, 32ul), &dw, &dh, NULL);
                    if (sc.x > 0 || sc.y > 0 || (int64_t)sc.x + sc.w < (int64_t)dw || (int64_t)sc.y + sc.h < (int64_t)dh)
                        goto bail;
                }
                goto ends;
            }
            case OP_CLEAR_COLOR: case OP_TF_STATE:
                goto bail;
            case OP_UPDATE_UB: case OP_COPY_B2B: case OP_BARRIER:
            case OP_REPORT_COUNTER: case OP_REPORT_VALUE: case OP_RESET_COUNTER:
            case OP_SIGNAL_EVENT: case OP_FENCE_SYNC:
            case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: case OP_COPY_STRIDE:
            case OP_TF_BIND: case OP_BIND_AS: case OP_BEGIN:
                break;
            default:
                if (!draw_binding_op(hq.op)) goto bail;
                break;
        }
    }
bail:
    used = load_mask;
ends:
    g_rt_diff = saved_diff;
    return load_mask & ~used;
}
