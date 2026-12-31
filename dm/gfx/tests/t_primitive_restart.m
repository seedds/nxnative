// Indexed lists, fans and quads keep restart-separated polygons apart on the real GPU (CPU and GPU compaction paths).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c,label) do { checks++; if (!(c)) { failed++; fprintf(stderr,"FAIL: %s\n",label); } } while(0)

enum { INDIRECT = 5, RESTART_OFF = 6, MULTI = 7 };
static void run_case(prog_t *pg, void *mem, size_t page, uint64_t serial, int prim, int isz, uint32_t restart,
                     const uint32_t *src, unsigned count, int upload, int base_vertex, int expect_lit, const char *tag) {
    nvn_dirty_open(mem, page * 2);
    for (unsigned i = 0; src && i < count; i++) memcpy((uint8_t *)mem + (size_t)i * isz, &src[i], (size_t)isz);
    if (upload == INDIRECT || upload == MULTI) {
        uint32_t args[] = {src ? count - 1 : count, 1, src ? 1u : (uint32_t)base_vertex, src ? (uint32_t)base_vertex : 3u, 3};
        memcpy((uint8_t *)mem + page / 2, args, sizeof args);
        if (upload == MULTI) {
            uint32_t extra[] = {6, 1, 16, 0, 1}; // second record followed by the live count of one
            memcpy((uint8_t *)mem + page / 2 + 20, extra, sizeof extra);
        }
    }
    memset((uint8_t *)mem + page, 0, page);
    nvn_dirty_close();
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 32, .height = 16, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&t, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out); mtl_tex_init(&t); serial_put(t.serial, out);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
    S.prog = pg; S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    S.restart = (p_prim_restart){upload != RESTART_OFF, restart};
    if (prim == 8) { S.poly.front = NVN_FRONT_FACE_CCW; S.poly.cull = NVN_FACE_BACK; }
    if (upload && src) {
        mtl_sub_copy((uint64_t)mem, (uint64_t)mem + page, (uint64_t)count * (uint64_t)isz);
        if (upload == 2) mtl_sub_fill((uint64_t)mem, (uint64_t)count * (uint64_t)isz, 0);
    }
    p_draw_idx di = {.prim = prim, .count = (int32_t)count, .itype = isz == 1 ? 0 : isz == 2 ? 1 : 2,
                     .base_vertex = base_vertex, .ibuf = (uint64_t)mem + (upload ? page : 0), .instances = 1};
    if (upload == 3) {
        // The restart helper ends this pass and lands the unrelated update.
        // Its write must precede the compaction's write-epoch snapshot.
        rp_begin_ex(0);
        uint32_t uniform = 1;
        mtl_sub_update(&uniform, (uint64_t)mem + 1024, sizeof uniform);
        CHECK(g_nubd == 1, "the unrelated update waits in the open pass");
    }
    p_draw_idx later = di, changed = di;
    later.ibuf += 256;
    changed.ibuf += 512;
    struct {
        op_hdr update;
        uint64_t dst, bytes;
        uint32_t value, pad;
        op_hdr draw_later;
        p_draw_idx later;
        op_hdr draw_changed;
        p_draw_idx changed;
        op_hdr end;
    } next;
    if (upload == 4) {
        uint64_t bytes = (uint64_t)count * isz;
        mtl_sub_copy((uint64_t)mem, later.ibuf, bytes);
        mtl_sub_copy((uint64_t)mem, changed.ibuf, bytes);
        next = (typeof(next)){
            {OP_UPDATE_UB, 32}, changed.ibuf, 4, 0, 0,
            {OP_DRAW_IDX, 8 + sizeof later}, later,
            {OP_DRAW_IDX, 8 + sizeof changed}, changed, {OP_END, 8},
        };
        g_exec_next = (const uint8_t *)&next;
    }
    p_draw dw = {.prim = prim, .count = (int32_t)count, .first = base_vertex, .instances = 1};
    if (upload == INDIRECT) {
        uint64_t args = (uint64_t)mem + page / 2;
        mtl_sub_copy(args, args + page, 20);
        dw.ind = di.ind = args + page;
        dw.first = di.base_vertex = 0;
        dw.count = di.count = 0;
    }
    if (upload == MULTI) {
        uint64_t args = (uint64_t)mem + page / 2;
        mtl_sub_copy(args, args + page, 40);
        p_multi_draw m = {.ind = args + page, .cnt = args + page + 36, .stride = 20, .max = 2, .prim = prim, .itype = -1};
        uint64_t before = g_md_counted;
        draw_multi(&m);
        CHECK(g_md_counted == before + 1, "multi-draw resolves exactly one live record");
    } else if (src) draw(NULL, &di); else draw(&dw, NULL);
    // Solid coverage alone cannot distinguish the two possible diagonals.
    id<MTLBuffer> strip_buffer = nil;
    uint32_t *strip_args = NULL, *strip_indices = NULL;
    if (prim == 8 && src && upload && upload != INDIRECT) {
        const trst_ent *e = trst_find(&di, trst_restart(S.restart));
        if (e) for (NvArena *a in g_sub_arenas) if (e->gpu >= a->gpu && e->args + 20 <= a->gpu + a->buf.length) {
            strip_buffer = a->buf;
            strip_indices = (uint32_t *)((uint8_t *)strip_buffer.contents + (e->gpu - a->gpu));
            strip_args = (uint32_t *)((uint8_t *)strip_buffer.contents + (e->args - a->gpu));
        }
        CHECK(strip_args, "GPU strip assembly has a readable argument record");
    }
    if (upload == 4) {
        g_exec_next = NULL;
        const trst_ent *e = trst_find(&later, restart);
        CHECK(e && e->args, "a later draw with disjoint indices shares the compaction batch");
        CHECK(!trst_find(&changed, restart), "a later draw whose indices change stays out of the batch");
        uint64_t args = e ? e->args : 0, runs = g_trst_runs;
        mtl_sub_update(&next.value, changed.ibuf, sizeof next.value);
        ubd_land();
        draw(NULL, &later);
        e = trst_find(&later, restart);
        CHECK(e && e->args == args && g_trst_runs == runs, "landing the unrelated inline update retains the prepared draw");
        g_vbuf_write_epoch++;   // model a shader write before a copy orders it
        mtl_sub_copy((uint64_t)mem, changed.ibuf, sizeof next.value);
        CHECK(!trst_find(&later, restart), "a disjoint copy still invalidates compaction after an unknown shader write");
    }
    if (upload == 3) {
        const trst_ent *tr = trst_find(&di, restart);
        CHECK(tr && tr->args, "ending the pass retains the newly compacted indices");
        atomic_fetch_add(&g_pool_gen, 1);
        CHECK(!trst_find(&di, restart) && trst_prepared(tr), "an unrelated pool change preserves the resolved draw without reusing its cache entry later");
    }
    uint64_t fence = mtl_sub_commit();
    CHECK(mtl_wait(fence, 5000000000ull), "restart draw completes");
    CHECK(!mtl_last_commit_error(), "restart draw has no GPU error");
    if (strip_args) {
        uint32_t reference[3 * count];
        uint32_t n = nvn_expand_primitive(reference, (const uint8_t *)src, count, 4, 8, upload != RESTART_OFF, restart);
        CHECK(strip_args[0] == n && !memcmp(strip_indices, reference, n * 4), "GPU strip indices match CPU order");
    }
    uint8_t pixels[32 * 16 * 4];
    [out getBytes:pixels bytesPerRow:32 * 4 fromRegion:MTLRegionMake2D(0, 0, 32, 16) mipmapLevel:0];
    int good = 1;
    for (int y = 3; y < 13; y++) for (int x = 0; x < 32; x++) {
        int lit = expect_lit == 2 ? x >= 2 && x < 30 : expect_lit && ((x >= 2 && x < 11) || (x >= 21 && x < 30));
        good &= (pixels[(y * 32 + x) * 4] > 127) == lit;
    }
    if (!good) {
        fprintf(stderr, "%s row8:", tag);
        for (int x = 0; x < 32; x++) fprintf(stderr, "%c", pixels[(8 * 32 + x) * 4] > 127 ? '#' : '.');
        fputc('\n', stderr);
    }
    CHECK(good, tag);
    printf("%s %s\n", tag, good ? "PASS" : "FAIL");
    mtl_tex_release(&t);
}

int main(void) { @autoreleasepool {
    setenv("DM_NVN_UB_LAZY", "1", 1);
    mtl_init(); NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 v(uint i [[vertex_id]]){if(i>=16)return float4((i&1)?.9:-.9,.8*(int((i-16)/2)-1),.5,1);"
        "const float2 p[8]={float2(-.9,-.8),float2(-.3,-.8),float2(-.3,.8),float2(-.9,.8),float2(.3,-.8),float2(.9,-.8),float2(.9,.8),float2(.3,.8)};return float4(p[i%8],.5,1);}\n"
        "fragment float4 f(){return float4(1,0,0,1);}\n" options:nil error:&error];
    CHECK(lib != nil, "synthetic shaders compile"); if (!lib) return 1;
    NvProg *pr = [NvProg new]; pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
    pr->sh[0]->fn = [lib newFunctionWithName:@"v"]; pr->sh[1]->fn = [lib newFunctionWithName:@"f"]; pr->sh[1]->stage = 1;
    pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 1;
    prog_t pg = {.serial = 99501}; serial_put(pg.serial, pr);
    size_t page = (size_t)getpagesize(); void *mem = NULL;
    if (posix_memalign(&mem, page, page * 2)) return 2;
    mtl_pool_add(mem, page * 2); nvn_dirty_add_range(mem, page * 2);
    uint64_t serial = 99600;
    for (int isz = 1; isz <= 4; isz *= 2) for (int custom = 0; custom < 2; custom++) for (int prim = 4; prim <= 8; prim++) for (int upload = 0; upload < (prim == 4 || prim == 8 ? 3 : 1); upload++) {
        if (prim == 5) continue;
        uint32_t restart = custom ? 13 : isz == 1 ? 255 : isz == 2 ? 65535 : UINT32_MAX;
        uint32_t indices[] = {restart, 0, 1, restart, restart, 0, 1, 2, 3, restart, 4, 5, 6, 7, restart};
        uint32_t triangles[] = {restart, 0, 1, restart, restart, 0, 1, 2, 0, 2, 3, restart, 4, 5, 6, 4, 6, 7, restart, 0, 1};
        uint32_t strip[] = {restart, 0, 1, restart, restart, 0, 1, 3, 2, 6, restart, 4, 5, 7, 6, restart};
        const uint32_t *src = prim == 4 ? triangles : prim == 8 ? strip : indices;
        unsigned count = (prim == 4 ? sizeof triangles : prim == 8 ? sizeof strip : sizeof indices) / 4;
        char tag[96]; snprintf(tag, sizeof tag, "indices=%d custom=%d prim=%d upload=%d", isz, custom, prim, upload);
        run_case(&pg, mem, page, serial++, prim, isz, restart, src, count, upload, 0, 1, tag);
    }

    // Multi-chunk GPU/CPU compaction (> 256 indices): exercises chunk carries (have = 1 and 2 across 256/512) and boundary restarts.
    {
        uint32_t big[600]; unsigned k = 0;
        const uint32_t rst = 65535;
        // Fill up to index 254 with restart-separated incomplete stubs so chunk 0 ends with carry_have = 2 (0, 1 at 254, 255) and vertex 2 at 256 completes triangle (0, 1, 2).
        while (k < 252) { big[k++] = rst; big[k++] = 0; big[k++] = 1; }
        big[k++] = rst; big[k++] = rst; // 252, 253
        big[k++] = 0; big[k++] = 1;     // 254, 255 -> carry_have = 2 into chunk 1
        big[k++] = 2;                   // 256 -> completes (0, 1, 2)
        big[k++] = 0; big[k++] = 2; big[k++] = 3; // 257..259 -> (0, 2, 3)
        big[k++] = rst;                 // 260
        // Pad to index 511 so chunk 1 ends with carry_have = 1 (vertex 4 at 511), and 512, 513 complete triangle (4, 5, 6).
        while (k < 510) { big[k++] = rst; big[k++] = 2; }
        big[k++] = rst;                 // 510
        big[k++] = 4;                   // 511 -> carry_have = 1 into chunk 2
        big[k++] = 5; big[k++] = 6;     // 512, 513 -> completes (4, 5, 6)
        big[k++] = 4; big[k++] = 6; big[k++] = 7; // 514..516 -> (4, 6, 7)
        big[k++] = rst; big[k++] = 0;   // trailing incomplete
        for (int upload = 0; upload <= 2; upload++) {
            char tag[96]; snprintf(tag, sizeof tag, "multichunk upload=%d", upload);
            run_case(&pg, mem, page, serial++, 4, 2, rst, big, k, upload, 0, 1, tag);
        }
    }

    // Zero complete triangles (only restarts and incomplete groups): no GPU error and framebuffer stays blank.
    {
        uint32_t empty_tri[] = {65535, 0, 1, 65535, 65535, 2, 3, 65535, 4};
        for (int upload = 0; upload <= 1; upload++) {
            char tag[96]; snprintf(tag, sizeof tag, "empty_tri upload=%d", upload);
            run_case(&pg, mem, page, serial++, 4, 2, 65535, empty_tri, (unsigned)(sizeof empty_tri / 4), upload, 0, 0, tag);
        }
    }

    // Base vertex applied after restart comparison: restart index 8 matches raw 8 (not 0+8) and base_vertex=8 shifts p[i%8] back onto the two quads.
    {
        uint32_t shifted[] = {8, 0, 1, 8, 0, 1, 2, 0, 2, 3, 8, 4, 5, 6, 4, 6, 7, 8};
        for (int upload = 0; upload <= 1; upload++) {
            char tag[96]; snprintf(tag, sizeof tag, "base_vertex upload=%d", upload);
            run_case(&pg, mem, page, serial++, 4, 2, 8, shifted, (unsigned)(sizeof shifted / 4), upload, 8, 1, tag);
        }
    }

    // No restart markers present while S.restart.on=1: CPU fast path skips compaction, GPU path compacts identically.
    {
        uint32_t plain[] = {0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7};
        for (int upload = 0; upload <= 1; upload++) {
            char tag[96]; snprintf(tag, sizeof tag, "no_marker upload=%d", upload);
            run_case(&pg, mem, page, serial++, 4, 2, 65535, plain, (unsigned)(sizeof plain / 4), upload, 0, 1, tag);
        }
    }
    {
        uint32_t triangles[] = {65535, 0, 1, 65535, 0, 1, 2, 0, 2, 3, 65535, 4, 5, 6, 4, 6, 7};
        run_case(&pg, mem, page, serial++, 4, 2, 65535, triangles, (unsigned)(sizeof triangles / 4), 3, 0, 1,
                 "compaction after an unrelated deferred update");
        run_case(&pg, mem, page, serial++, 4, 2, 65535, triangles, (unsigned)(sizeof triangles / 4), 4, 0, 1,
                 "compaction batches draws across a disjoint inline update");
    }

    CHECK(g_mdi_waits == 0, "triangle-list restart compaction never stalls on mdi_wait");
    CHECK(g_trst_runs > 0, "GPU compaction path exercised");

    // Two quads sharing an edge, including the repeated seam pair emitted by a ribbon renderer.
    uint32_t ribbon[] = {0,1,2,3,2,3,4,5};
    run_case(&pg, mem, page, serial++, 8, 4, 16, ribbon, 8, 0, 16, 2, "repeated pair and base vertex");
    run_case(&pg, mem, page, serial++, 8, 4, 2, ribbon, 8, RESTART_OFF, 16, 2, "GPU strip restart disabled");
    run_case(&pg, mem, page, serial++, 8, 4, 0, NULL, 7, 0, 16, 2, "arrays first, odd tail");
    run_case(&pg, mem, page, serial++, 8, 4, 0, NULL, 6, INDIRECT, 16, 2, "indirect arrays first");
    run_case(&pg, mem, page, serial++, 8, 4, 0, NULL, 6, MULTI, 16, 2, "multi-draw arrays");
    uint32_t offset[] = {42,0,1,3,2,8,4,5,7,6};
    run_case(&pg, mem, page, serial++, 8, 2, 8, offset, 10, INDIRECT, 8, 1, "indirect first index and base vertex");
    uint32_t empty[] = {0,1,2,99,3,4,5};
    run_case(&pg, mem, page, serial++, 8, 1, 99, empty, 7, 1, 0, 0, "GPU strip with no complete pair of edges");
    uint32_t seam[264];
    for (unsigned i = 0; i < 264; i++) seam[i] = 99;
    // The fourth vertex lands on lane 0, 1 or 2 of the next chunk.
    for (unsigned i = 0; i < 3; i++) {
        seam[252+i] = 99;
        memcpy(seam + 253 + i, ribbon, sizeof ribbon);
        run_case(&pg, mem, page, serial++, 8, 4, 99, seam, 264, 1, 16, 2, "GPU strip crosses chunk boundary");
    }

    // Flat shading: both triangles of each quad share vertex A as Metal's first (provoking) vertex.
    {
        id<MTLLibrary> flib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct vo { float4 pos [[position]]; float4 col [[flat]]; };\n"
            "vertex vo v(uint i [[vertex_id]]){\n"
            "  const float2 p[8]={float2(-.9,-.8),float2(-.3,-.8),float2(-.3,.8),float2(-.9,.8),float2(.3,-.8),float2(.9,-.8),float2(.9,.8),float2(.3,.8)};\n"
            "  return {float4(p[i%8],.5,1), (i%4u)==0u ? float4(1,0,0,1) : float4(0,1,0,1)};\n"
            "}\n"
            "fragment float4 f(vo in [[stage_in]]){ return in.col; }\n" options:nil error:&error];
        CHECK(flib != nil, "flat-shading shaders compile");
        if (flib) {
            NvProg *fpr = [NvProg new]; fpr->sh[0] = [NvShader new]; fpr->sh[1] = [NvShader new];
            fpr->sh[0]->fn = [flib newFunctionWithName:@"v"]; fpr->sh[1]->fn = [flib newFunctionWithName:@"f"]; fpr->sh[1]->stage = 1;
            fpr->sh[1]->rf.color_known = 1; fpr->sh[1]->rf.color_mask = 1;
            prog_t fpg = {.serial = 99502}; serial_put(fpg.serial, fpr);
            uint32_t qs[] = {0, 1, 3, 2, 99, 4, 5, 7, 6};
            for (int upload = 0; upload < 2; upload++) {
                nvn_dirty_open(mem, page * 2);
                memcpy(mem, qs, sizeof qs);
                memset((uint8_t *)mem + page, 0, page);
                nvn_dirty_close();
                tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial++};
                t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 32, .height = 16, .depth = 1, .levels = 1, .samples = 1};
                MTLTextureDescriptor *td = tex_desc(&t, 0); td.storageMode = MTLStorageModeShared;
                id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out); mtl_tex_init(&t); serial_put(t.serial, out);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
                R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
                S.prog = &fpg; S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.front = NVN_FRONT_FACE_CCW; S.poly.cull = NVN_FACE_BACK;
                S.color.blend_en = 0; S.chmask.mask = 0xffff; S.restart = (p_prim_restart){1, 99};
                if (upload) mtl_sub_copy((uint64_t)mem, (uint64_t)mem + page, sizeof qs);
                p_draw_idx di = {.prim = 8, .count = 9, .itype = 2, .ibuf = (uint64_t)mem + (upload ? page : 0), .instances = 1};
                draw(NULL, &di);
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "flat quad strip completes");
                uint8_t px[32 * 16 * 4];
                [out getBytes:px bytesPerRow:32 * 4 fromRegion:MTLRegionMake2D(0, 0, 32, 16) mipmapLevel:0];
                int good = 1;
                for (int y = 3; y < 13; y++) for (int x = 0; x < 32; x++) {
                    int lit = (x >= 2 && x < 11) || (x >= 21 && x < 30);
                    uint8_t r = px[(y * 32 + x) * 4], g = px[(y * 32 + x) * 4 + 1];
                    good &= lit ? (r > 127 && g < 127) : (r < 127 && g < 127);
                }
                CHECK(good, upload ? "GPU quad strip flat provoking vertex" : "CPU quad strip flat provoking vertex");
                mtl_tex_release(&t);
            }
        }
    }

    // Pre-Apple10 pv_mesh fallback: GPU-written and unaligned indexed quad strips must drain/read cleanly without dropping the draw.
    {
        MTLCompileOptions *opts = [MTLCompileOptions new]; opts.languageVersion = MTLLanguageVersion3_2;
        NSString *pmsrc = [NSString stringWithFormat:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct vout { float4 pos [[position]]; };\n"
            "struct pout { uint dummy; };\n"
            "struct dm_pv_draw { device const uchar *ib; device const uint *ind; uint itype, prim, first, count; int base_vertex; uint base_instance, restart, ri; };\n"
            "[[mesh]] void dm_pvm(metal::mesh<vout, pout, 24, 8, metal::topology::triangle> m, constant dm_pv_draw &d [[buffer(%d)]], uint t [[thread_index_in_threadgroup]], uint3 tg [[threadgroup_position_in_grid]]) {\n"
            "  const float2 p[8]={float2(-.9,-.8),float2(-.3,-.8),float2(-.3,.8),float2(-.9,.8),float2(.3,-.8),float2(.9,-.8),float2(.9,.8),float2(.3,.8)};\n"
            "  uint np = min(8u, d.count / 3u - tg.x * 8u);\n"
            "  if (t < np * 3u) {\n"
            "    uint ix = ((device const uint *)d.ib)[tg.x * 24u + t] + uint(d.base_vertex);\n"
            "    m.set_vertex(t, vout{float4(p[ix %% 8u], .5, 1)});\n"
            "  }\n"
            "  if (t == 0u) m.set_primitive_count(np);\n"
            "  threadgroup_barrier(mem_flags::mem_threadgroup);\n"
            "  if (t < np) { uint b = t * 3u; m.set_index(b, b); m.set_index(b+1, b+1); m.set_index(b+2, b+2); m.set_primitive(t, pout{0}); }\n"
            "}\n"
            "fragment float4 main0() { return float4(1, 0, 0, 1); }\n", DMSH_PVM_DRAW_SLOT];
        id<MTLLibrary> pvlib = [g_dev newLibraryWithSource:pmsrc options:opts error:&error];
        CHECK(pvlib != nil, "pv_mesh quad strip shaders compile");
        if (pvlib) {
            int save_pv_hw = g_pv_hw; g_pv_hw = 0;
            NvProg *ppr = [NvProg new]; ppr->sh[0] = [NvShader new]; ppr->sh[1] = [NvShader new];
            ppr->sh[0]->fn = [lib newFunctionWithName:@"v"]; ppr->sh[0]->pvm_lib = pvlib;
            ppr->sh[0]->rf.pvm_prims = 8; ppr->sh[0]->rf.pvm_mask = 1;
            ppr->sh[1]->fn = [lib newFunctionWithName:@"f"]; ppr->sh[1]->stage = 1;
            ppr->sh[1]->pv_lib = pvlib; ppr->sh[1]->pv_lib_state = 1;
            ppr->sh[1]->rf.pv_mask = 1; ppr->sh[1]->rf.color_known = 1; ppr->sh[1]->rf.color_mask = 1;
            prog_t ppg = {.serial = 99503}; serial_put(ppg.serial, ppr);
            uint32_t qs[] = {0, 1, 3, 2, 99, 4, 5, 7, 6};
            for (int mode = 0; mode < 2; mode++) {
                // mode 0: GPU-written (pend_hits) indices; mode 1: unaligned CPU-visible 32-bit indices
                nvn_dirty_open(mem, page * 2);
                memcpy((uint8_t *)mem + (mode ? 2 : 0), qs, sizeof qs);
                memset((uint8_t *)mem + page, 0, page);
                nvn_dirty_close();
                tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial++};
                t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 32, .height = 16, .depth = 1, .levels = 1, .samples = 1};
                MTLTextureDescriptor *td = tex_desc(&t, 0); td.storageMode = MTLStorageModeShared;
                id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out); mtl_tex_init(&t); serial_put(t.serial, out);
                state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
                R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
                S.prog = &ppg; S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.front = NVN_FRONT_FACE_CCW; S.poly.cull = NVN_FACE_BACK;
                S.color.blend_en = 0; S.chmask.mask = 0xffff; S.restart = (p_prim_restart){1, 99};
                if (!mode) mtl_sub_copy((uint64_t)mem, (uint64_t)mem + page, sizeof qs);
                p_draw_idx di = {.prim = 8, .count = 9, .itype = 2, .ibuf = (uint64_t)mem + (mode ? 2 : page), .instances = 1};
                uint64_t before_draws = g_pvm_draws;
                draw(NULL, &di);
                CHECK(g_pvm_draws == before_draws + 1, mode ? "pv_mesh unaligned quad strip encoded" : "pv_mesh GPU-written quad strip encoded");
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "pv_mesh quad strip completes");
                uint8_t px[32 * 16 * 4];
                [out getBytes:px bytesPerRow:32 * 4 fromRegion:MTLRegionMake2D(0, 0, 32, 16) mipmapLevel:0];
                int good = 1;
                for (int y = 3; y < 13; y++) for (int x = 0; x < 32; x++) {
                    int lit = (x >= 2 && x < 11) || (x >= 21 && x < 30);
                    good &= (px[(y * 32 + x) * 4] > 127) == lit;
                }
                CHECK(good, mode ? "pv_mesh unaligned quad strip pixels" : "pv_mesh GPU-written quad strip pixels");
                mtl_tex_release(&t);
            }
            g_pv_hw = save_pv_hw;
        }
    }

    // Clean trst_prescan skips re-scanning across unrelated OP_UPDATE_UB epoch bumps, and re-arms on scan-stop boundaries.
    {
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        uint64_t ub_dst = (uint64_t)mem + page + 256;
        struct { op_hdr h; p_draw_idx d; } cmd_draw = {{OP_DRAW_IDX, sizeof(op_hdr) + sizeof(p_draw_idx)},
            {.prim = 4, .count = 6, .itype = 1, .ibuf = (uint64_t)mem, .instances = 1}};
        struct { op_hdr h; uint64_t dst, bytes; uint32_t v[2]; } cmd_ub = {{OP_UPDATE_UB, sizeof(op_hdr) + 24}, ub_dst, 8, {1, 2}};
        op_hdr cmd_end = {OP_END, sizeof(op_hdr)};
        uint8_t stream[256]; size_t pos = 0;
        memcpy(stream + pos, &cmd_ub, sizeof cmd_ub); pos += sizeof cmd_ub;
        memcpy(stream + pos, &cmd_draw, sizeof cmd_draw); pos += sizeof cmd_draw;
        memcpy(stream + pos, &cmd_end, sizeof cmd_end); pos += sizeof cmd_end;
        S.restart = (p_prim_restart){1, 0xffff};
        g_exec_next = stream; g_ret_n = 0;
        g_trst_pre_clean = 0; g_trst_n = 0; g_wr_epoch++;
        trst_prescan();
        CHECK(g_trst_pre_clean == 1 && g_trst_n == 0, "clean trst_prescan marks empty span clean");
        // Put a GPU-written draw into the stream without advancing g_trst_scan_gen: an unrelated OP_UPDATE_UB epoch bump must keep the clean span cached.
        uint64_t dirty_ib = (uint64_t)mem + page;
        mtl_sub_update(cmd_ub.v, ub_dst, 8); ubd_land();
        cmd_draw.d.ibuf = dirty_ib;
        pend_add(dirty_ib, 12, 2);
        memcpy(stream + sizeof cmd_ub, &cmd_draw, sizeof cmd_draw);
        trst_prescan();
        CHECK(g_trst_n == 0, "unrelated OP_UPDATE_UB does not force quadratic trst_prescan re-scan");
        g_trst_scan_gen++; g_wr_epoch++;
        trst_prescan();
        CHECK(g_trst_n == 1 && g_trst[0].ibuf == dirty_ib, "scan-stop boundary re-arms trst_prescan");
        g_exec_next = NULL;
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "trst_prescan test submission completes");
    }

    nvn_dirty_remove_range(mem); mtl_pool_del(mem); mtl_drain(); free(mem);
    printf("primitive restart: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}}
