// Indexed lists, fans and quads keep restart-separated polygons apart on the real GPU (CPU and GPU compaction paths).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c,label) do { checks++; if (!(c)) { failed++; fprintf(stderr,"FAIL: %s\n",label); } } while(0)

static void run_case(prog_t *pg, void *mem, size_t page, uint64_t serial, int prim, int isz, uint32_t restart,
                     const uint32_t *src, unsigned count, int upload, int base_vertex, int expect_lit, const char *tag) {
    nvn_dirty_open(mem, page * 2);
    for (unsigned i = 0; i < count; i++) memcpy((uint8_t *)mem + (size_t)i * isz, &src[i], (size_t)isz);
    memset((uint8_t *)mem + page, 0, page);
    nvn_dirty_close();
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 32, .height = 16, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&t, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out); mtl_tex_init(&t); serial_put(t.serial, out);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
    S.prog = pg; S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    S.restart = (p_prim_restart){1, restart};
    if (upload) {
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
    draw(NULL, &di);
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
    uint8_t pixels[32 * 16 * 4];
    [out getBytes:pixels bytesPerRow:32 * 4 fromRegion:MTLRegionMake2D(0, 0, 32, 16) mipmapLevel:0];
    int good = 1;
    for (int y = 3; y < 13; y++) for (int x = 0; x < 32; x++) {
        int lit = expect_lit ? ((x >= 2 && x < 11) || (x >= 21 && x < 30)) : 0;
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
        "vertex float4 v(uint i [[vertex_id]]){const float2 p[8]={float2(-.9,-.8),float2(-.3,-.8),float2(-.3,.8),float2(-.9,.8),float2(.3,-.8),float2(.9,-.8),float2(.9,.8),float2(.3,.8)};return float4(p[i%8],.5,1);}\n"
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
    for (int isz = 1; isz <= 4; isz *= 2) for (int custom = 0; custom < 2; custom++) for (int prim = 4; prim <= 7; prim++) for (int upload = 0; upload < (prim == 4 ? 3 : 1); upload++) {
        if (prim == 5) continue;
        uint32_t restart = custom ? 13 : isz == 1 ? 255 : isz == 2 ? 65535 : UINT32_MAX;
        uint32_t indices[] = {restart, 0, 1, restart, restart, 0, 1, 2, 3, restart, 4, 5, 6, 7, restart};
        uint32_t triangles[] = {restart, 0, 1, restart, restart, 0, 1, 2, 0, 2, 3, restart, 4, 5, 6, 4, 6, 7, restart, 0, 1};
        const uint32_t *src = prim == 4 ? triangles : indices;
        unsigned count = prim == 4 ? (unsigned)(sizeof triangles / 4) : (unsigned)(sizeof indices / 4);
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

    nvn_dirty_remove_range(mem); mtl_pool_del(mem); mtl_drain(); free(mem);
    printf("primitive restart: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}}
