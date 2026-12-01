// Indirect draw conversion cache (g_ixc) across native task/mesh draws and draw shader writes:
// 1. Native DrawMeshTasks no longer bumps g_wr_epoch unconditionally, so indirect quads/fans/8-bit
//    draws stay cached across mesh draws in the same render pass without splitting it.
// 2. Storage buffers proven read-only (sh->sb_ro) do not count as shader writes in prog_swrites, so
//    an ordering barrier after them keeps conversions cached without splitting the pass.
// 3. Real GPU shader writes (mesh or fragment) to indirect argument records or 8-bit index buffers
//    (including through a sparse virtual pool alias) followed by ORDER_INDIRECT_DATA or
//    ORDER_PRIMITIVES invalidate g_ixc and re-convert after the write.
// 4. Sparse-aliased writes invalidate drw_valid() so mdi_count cannot trust a pre-write drain.
#import <Foundation/Foundation.h>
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

enum { PIXELS = 8 };
static _Alignas(16) uint8_t storage[32 * 1024];
static int checks, failures;
#define CHECK(c, msg) do { int ok_ = !!(c); checks++; if (!ok_) { failures++; fprintf(stderr, "FAIL line %d: %s\n", __LINE__, (msg)); } } while (0)

typedef struct {
    prog_t quad_green, quad_red, idx_red;
    prog_t mesh_ro, mesh_sbro, mesh_wr_rec, mesh_wr_idx, frag_wr_rec;
} progs_t;

static NvShader *mk_sh(id<MTLLibrary> lib, NSString *name, int stage) {
    NvShader *s = [NvShader new];
    s->fn = [lib newFunctionWithName:name];
    s->stage = stage;
    snprintf(s->key, sizeof s->key, "ixc_mesh_%s", name.UTF8String);
    if (!s->fn) { fprintf(stderr, "missing test shader %s\n", name.UTF8String); exit(2); }
    return s;
}

static prog_t mk_gfx_prog(NvShader *vs, NvShader *fs) {
    NvProg *p = [NvProg new];
    p->sh[0] = vs; p->sh[1] = fs;
    prog_t pg = {.magic = MAGIC('P','R','O','G'), .serial = nvn_new_serial()};
    serial_put(pg.serial, p);
    return pg;
}

static prog_t mk_mesh_prog(NvShader *ms, NvShader *fs) {
    NvProg *p = [NvProg new];
    p->sh[4] = ms; p->sh[1] = fs;
    prog_t pg = {.magic = MAGIC('P','R','O','G'), .serial = nvn_new_serial()};
    serial_put(pg.serial, p);
    return pg;
}

static void exec_and_read(const uint8_t *cmds, uint8_t rgba[4], uint64_t *out_runs, uint64_t *out_splits) {
    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0);
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td];
    res_add(out);
    mtl_tex_init(&rt);
    serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    state_reset();
    memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t runs0 = g_ixc_runs, splits0 = g_ixc_splits;
    mtl_sub_begin();
    mtl_exec(cmds);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    CHECK(done, "Metal submission completed cleanly");
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    memcpy(rgba, &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4], 4);
    if (out_runs) *out_runs = g_ixc_runs - runs0;
    if (out_splits) *out_splits = g_ixc_splits - splits0;
    mtl_tex_release(&rt);
}

// Run: quad1 (green) -> mid draw (mesh or fragment, optional SSBO write) -> optional barrier -> draw2 (red)
static void run_case(const char *name, uint8_t *pool, uint64_t write_addr, const progs_t *pg,
                     const prog_t *mid_prog, int mid_is_mesh, int barrier, int draw2_indexed_u8,
                     int init_draw2_live, uint8_t want_r, uint8_t want_g, uint64_t want_runs, uint64_t want_splits) {
    uint64_t base = (uint64_t)(uintptr_t)pool;
    memset(pool, 0, 1024);
    // Quad 1 record at +0: 4 vertices, 1 instance
    uint32_t *rec1 = (uint32_t *)(pool + 0);
    rec1[0] = 4; rec1[1] = 1; rec1[2] = 0; rec1[3] = 0;
    // Draw 2 record at +64
    uint32_t *rec2 = (uint32_t *)(pool + 64);
    if (draw2_indexed_u8) {
        // DrawElementsIndirect: {count=3, instances=1, firstIndex=4, baseVertex=0, baseInstance=0}
        rec2[0] = 3; rec2[1] = 1; rec2[2] = 4; rec2[3] = 0; rec2[4] = 0;
        // 8-bit index buffer at +128; bytes +132..+134 (firstIndex=4) initially degenerate {0,0,0} unless init_draw2_live
        uint8_t *ib = pool + 128;
        if (init_draw2_live) { ib[4] = 0; ib[5] = 1; ib[6] = 2; }
    } else if (init_draw2_live) {
        rec2[0] = 4; rec2[1] = 1; rec2[2] = 0; rec2[3] = 0;
    }

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)&pg->quad_green, 3);
    h_nvnCommandBufferDrawArraysIndirect(&cb, NVN_DRAW_PRIMITIVE_QUADS, base + 0);

    if (write_addr) {
        h_nvnCommandBufferBindStorageBuffer(&cb, mid_is_mesh ? (NVNshaderStage)7 : NVN_SHADER_STAGE_FRAGMENT, 0, write_addr, 64);
    }
    if (mid_is_mesh) {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)mid_prog, 0x82);
        h_nvnCommandBufferDrawMeshTasks(&cb, 0, 1);
    } else {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)mid_prog, 3);
        h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    }
    if (barrier) h_nvnCommandBufferBarrier(&cb, barrier);

    if (draw2_indexed_u8) {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)&pg->idx_red, 3);
        h_nvnCommandBufferDrawElementsIndirect(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_BYTE, base + 128, base + 64);
    } else {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)&pg->quad_red, 3);
        h_nvnCommandBufferDrawArraysIndirect(&cb, NVN_DRAW_PRIMITIVE_QUADS, base + 64);
    }
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);
    uint8_t rgba[4] = {0}; uint64_t runs = 0, splits = 0;
    exec_and_read((const uint8_t *)(uintptr_t)handle, rgba, &runs, &splits);
    free((void *)(uintptr_t)handle);

    int ok = rgba[0] == want_r && rgba[1] == want_g && runs == want_runs && splits == want_splits;
    printf("%-52s pixel=%u,%u runs=%llu(want %llu) splits=%llu(want %llu) %s\n",
           name, rgba[0], rgba[1], (unsigned long long)runs, (unsigned long long)want_runs,
           (unsigned long long)splits, (unsigned long long)want_splits, ok ? "ok" : "FAILED");
    CHECK(ok, name);
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct V { float4 pos [[position]]; }; struct Block { uint first; };\n"
        "struct Args { device uint *dst [[id(0)]]; };\n"
        "using Mesh = metal::mesh<V, void, 3, 1, metal::topology::triangle>;\n"
        "vertex float4 v_quad(uint i [[vertex_id]]) {\n"
        "  const float2 p[4] = {float2(-1,-1), float2(1,-1), float2(1,1), float2(-1,1)};\n"
        "  return float4(p[i & 3], 0, 1);\n"
        "}\n"
        "vertex float4 v_tri(uint i [[vertex_id]]) {\n"
        "  const float2 p[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
        "  return float4(p[i % 3], 0, 1);\n"
        "}\n"
        "fragment float4 f_green() { return float4(0,1,0,1); }\n"
        "fragment float4 f_red() { return float4(1,0,0,1); }\n"
        "fragment float4 f_wr_rec(constant Args &a [[buffer(0)]]) {\n"
        "  a.dst[0] = 4u; a.dst[1] = 1u; a.dst[2] = 0u; a.dst[3] = 0u;\n"
        "  return float4(0,1,0,1);\n"
        "}\n"
        "[[object]] void block(object_data Block &b [[payload]], mesh_grid_properties grid, uint otg [[threadgroup_position_in_grid]], constant uint *draw [[buffer(29)]]) {\n"
        "  uint base = otg * 1024u; b.first = draw[1] + base; grid.set_threadgroups_per_grid(uint3(min(draw[0] - base, 1024u), 1u, 1u));\n"
        "}\n"
        "[[mesh]] void mesh_ro(Mesh m, const object_data Block &b [[payload]], uint tid [[thread_index_in_threadgroup]]) {\n"
        "  if (!tid) m.set_primitive_count(0);\n"
        "}\n"
        "[[mesh]] void mesh_sbro(Mesh m, const object_data Block &b [[payload]], uint tid [[thread_index_in_threadgroup]], constant Args &a [[buffer(0)]]) {\n"
        "  if (!tid) { (void)a.dst[0]; m.set_primitive_count(0); }\n"
        "}\n"
        "[[mesh]] void mesh_wr_rec(Mesh m, const object_data Block &b [[payload]], uint tid [[thread_index_in_threadgroup]], constant Args &a [[buffer(0)]]) {\n"
        "  if (!tid) { a.dst[0] = 4u; a.dst[1] = 1u; a.dst[2] = 0u; a.dst[3] = 0u; m.set_primitive_count(0); }\n"
        "}\n"
        "[[mesh]] void mesh_wr_idx(Mesh m, const object_data Block &b [[payload]], uint tid [[thread_index_in_threadgroup]], constant Args &a [[buffer(0)]]) {\n"
        "  if (!tid) { a.dst[0] = 0x00020100u; m.set_primitive_count(0); }\n"
        "}\n"
        options:nil error:&err];
    if (!lib) { fprintf(stderr, "MSL compile error: %s\n", err.localizedDescription.UTF8String); return 2; }

    NvShader *vq = mk_sh(lib, @"v_quad", 0), *vt = mk_sh(lib, @"v_tri", 0);
    NvShader *fg = mk_sh(lib, @"f_green", 1), *fr = mk_sh(lib, @"f_red", 1), *fw = mk_sh(lib, @"f_wr_rec", 1);
    fg->rf.color_known = fr->rf.color_known = fw->rf.color_known = 1;
    fg->rf.color_mask = fr->rf.color_mask = fw->rf.color_mask = 1;
    fw->rf.nb = 1; fw->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
    fw->ae = [fw->fn newArgumentEncoderWithBufferIndex:0]; fw->arg_len = fw->ae.encodedLength;

    id<MTLFunction> obj = [lib newFunctionWithName:@"block"];
    NvShader *m_ro = mk_sh(lib, @"mesh_ro", 4), *m_sbro = mk_sh(lib, @"mesh_sbro", 4);
    NvShader *m_wrec = mk_sh(lib, @"mesh_wr_rec", 4), *m_widx = mk_sh(lib, @"mesh_wr_idx", 4);
    NvShader *ms_all[4] = {m_ro, m_sbro, m_wrec, m_widx};
    for (int i = 0; i < 4; i++) {
        ms_all[i]->mesh_kind = 2; ms_all[i]->mesh_notask = 1; ms_all[i]->mesh_threads = 32; ms_all[i]->mesh_obj = obj;
        if (i > 0) {
            ms_all[i]->rf.nb = 1;
            ms_all[i]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
            ms_all[i]->ae = [ms_all[i]->fn newArgumentEncoderWithBufferIndex:0];
            ms_all[i]->arg_len = ms_all[i]->ae.encodedLength;
        }
    }
    m_sbro->sb_ro = 1u << 0;   // proven read-only by cb_extent.tsv

    progs_t pg = {
        .quad_green = mk_gfx_prog(vq, fg),
        .quad_red = mk_gfx_prog(vq, fr),
        .idx_red = mk_gfx_prog(vt, fr),
        .mesh_ro = mk_mesh_prog(m_ro, fg),
        .mesh_sbro = mk_mesh_prog(m_sbro, fg),
        .mesh_wr_rec = mk_mesh_prog(m_wrec, fg),
        .mesh_wr_idx = mk_mesh_prog(m_widx, fg),
        .frag_wr_rec = mk_gfx_prog(vt, fw),
    };

    // Verify prog_swrites honors sh->sb_ro
    CHECK(prog_swrites(serial_get(pg.mesh_sbro.serial)) == 0, "prog_swrites ignores sb_ro storage buffer");
    CHECK(prog_swrites(serial_get(pg.mesh_wr_rec.serial)) != 0, "prog_swrites detects writable mesh storage buffer");

    // Physical pool + sparse virtual alias pool mapping the same backing page
    size_t pg_sz = (size_t)getpagesize();
    size_t bytes = pg_sz < 65536 ? 65536 : pg_sz;
    uint8_t *pool = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (pool == MAP_FAILED) return 2;
    NVNmemoryPool phys = {0}, virt = {0};
    pool_builder_t pb = {.mem = pool, .size = bytes, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize(&phys, (const NVNmemoryPoolBuilder *)&pb), "physical pool initialized");
    pool_builder_t vb = {.mem = NULL, .size = bytes, .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL | 0x20};
    CHECK(h_nvnMemoryPoolInitialize(&virt, (const NVNmemoryPoolBuilder *)&vb), "virtual pool initialized");
    uint64_t phys_base = (uint64_t)(uintptr_t)pool;
    uint64_t virt_base = h_nvnMemoryPoolGetBufferAddress(&virt);   // take address before map so it keeps its own sparse VA
    map_req mr = {.phys = &phys, .poff = 0, .voff = 0, .size = bytes};
    CHECK(h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&mr), "sparse alias mapped");
    CHECK(virt_base != phys_base, "sparse virtual pool has distinct guest VA");
    CHECK(nvn_sparse_alias(virt_base, virt_base + 64) == 1, "nvn_sparse_alias detects virtual alias range");
    CHECK(nvn_sparse_alias(phys_base, phys_base + 64) == 0, "physical range is not flagged directly");

    // 1. Read-only native mesh draw between indirect quads: cache kept, zero render pass splits
    run_case("read-only mesh between indirect quads", pool, 0, &pg, &pg.mesh_ro, 1, 0, 0, 1, 255, 0, 1, 0);

    // 2. sb_ro mesh draw + GAME_BARRIER_FULL: not a real writer, cache kept, zero splits
    run_case("sb_ro mesh + ORDER_INDIRECT_DATA barrier", pool, phys_base + 256, &pg, &pg.mesh_sbro, 1,
             NVN_BARRIER_ORDER_INDIRECT_DATA_BIT | NVN_BARRIER_ORDER_PRIMITIVES_BIT, 0, 1, 255, 0, 1, 0);

    // 3. Disjoint mesh SSBO write without barrier: NVN does not order without barrier, zero splits
    run_case("disjoint mesh write, no barrier", pool, phys_base + 256, &pg, &pg.mesh_wr_rec, 1, 0, 0, 1, 255, 0, 1, 0);

    // 4. Mesh GPU write to indirect quad argument record + ORDER_INDIRECT_DATA: re-converted, red drawn, 0 ixc splits
    run_case("mesh GPU writes indirect rec + ORDER_INDIRECT_DATA", pool, phys_base + 64, &pg, &pg.mesh_wr_rec, 1,
             NVN_BARRIER_ORDER_INDIRECT_DATA_BIT, 0, 0, 255, 0, 2, 0);

    // 5. Same with ORDER_PRIMITIVES barrier
    run_case("mesh GPU writes indirect rec + ORDER_PRIMITIVES", pool, phys_base + 64, &pg, &pg.mesh_wr_rec, 1,
             NVN_BARRIER_ORDER_PRIMITIVES_BIT, 0, 0, 255, 0, 2, 0);

    // 6. Mesh GPU write to 8-bit host index buffer at firstIndex=4 + ORDER_INDIRECT_DATA: re-converted, red drawn
    run_case("mesh GPU writes u8 index buffer + ORDER_INDIRECT", pool, phys_base + 128 + 4, &pg, &pg.mesh_wr_idx, 1,
             NVN_BARRIER_ORDER_INDIRECT_DATA_BIT, 1, 0, 255, 0, 2, 0);

    // 7. Sparse-aliased mesh GPU write to indirect record (writes virt_base+64, read via phys_base+64) + barrier
    run_case("sparse-alias mesh writes indirect rec + barrier", pool, virt_base + 64, &pg, &pg.mesh_wr_rec, 1,
             NVN_BARRIER_ORDER_INDIRECT_DATA_BIT, 0, 0, 255, 0, 2, 0);

    // 8. Sparse-aliased mesh GPU write to 8-bit index buffer (writes virt_base+132, read via phys_base+128) + barrier
    run_case("sparse-alias mesh writes u8 index buf + barrier", pool, virt_base + 128 + 4, &pg, &pg.mesh_wr_idx, 1,
             NVN_BARRIER_ORDER_INDIRECT_DATA_BIT, 1, 0, 255, 0, 2, 0);

    // 9. Ordinary fragment shader writes indirect record + ORDER_INDIRECT_DATA: re-converted, red drawn
    run_case("fragment GPU writes indirect rec + barrier", pool, phys_base + 64, &pg, &pg.frag_wr_rec, 0,
             NVN_BARRIER_ORDER_INDIRECT_DATA_BIT, 0, 0, 255, 0, 2, 0);

    // 10. drw_note invalidates drw_valid() on sparse-aliased writes
    drw_drained();
    CHECK(drw_valid() == 1, "drw_valid true immediately after drain");
    drw_note(phys_base + 256, 16);
    CHECK(drw_valid() == 1 && !drw_hits(phys_base + 64, 4), "disjoint physical drw_note keeps drw_valid");
    drw_note(virt_base + 256, 16);
    CHECK(drw_valid() == 0, "sparse-aliased drw_note conservatively invalidates drw_valid");

    prog_t *all_pg[8] = {&pg.quad_green, &pg.quad_red, &pg.idx_red, &pg.mesh_ro, &pg.mesh_sbro, &pg.mesh_wr_rec, &pg.mesh_wr_idx, &pg.frag_wr_rec};
    for (int i = 0; i < 8; i++) serial_del(all_pg[i]->serial);
    h_nvnMemoryPoolFinalize(&virt);
    h_nvnMemoryPoolFinalize(&phys);
    mtl_drain();
    munmap(pool, bytes);
    printf("t_ixc_mesh: %d checks, %d failed\n", checks, failures);
    return failures != 0;
} }
