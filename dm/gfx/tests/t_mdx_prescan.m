// Indirect-count multi-draws after an ordinary draw in the same render pass (nvn_mtl.m mdx_prescan): once the game has drawn one, the pass the ordinary draw opens
// copies their records first and is not split for them. An ORDER_INDIRECT_DATA barrier after a draw with shader writes ends the pass and invalidates those copies
// (g_mdx_wr): the multi-draw after it copies again before its pass opens (runs=2, splits=0); the same barrier with no shader write since the copies keeps them.
// A real fragment producer also checks ORDER_PRIMITIVES: the count starts at zero, the shader writes 65535, and a later indexed draw must paint red with its new mask.
// Two multi-draws over the same records with the same count (mdx_idx): a record both reach at one index shares its mask, at two indices it needs two.
#import <Foundation/Foundation.h>
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) {
    (void)p;
    return NULL;
}
module_t *g_mod;
int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

enum { MAXD = 4, STRIDE = 16, PIXELS = 8 };
static _Alignas(16) uint8_t storage[16 * 1024];

// The pool: the count at +0 (written on the GPU from +16), the multi-draw's {count, instances, first, base instance} records at +256
static int run(const char *name, uint8_t *pool, prog_t *green, prog_t *red, int barrier, int writer, uint32_t live, uint64_t want_runs, uint64_t want_splits, int want_pre) {
    uint64_t base = (uint64_t)(uintptr_t)pool;
    uint32_t *rec = (uint32_t *)(pool + 256);
    memset(rec, 0, MAXD * STRIDE);
    rec[0] = 3; rec[1] = 1;   // the first draw covers the target; the others draw nothing
    NvProg *gp = serial_get(green->serial);
    gp->c_sw = writer ? 2 : 1;   // prog_swrites: the ordinary draw's vertex stage writes memory (only the host's bookkeeping; the shader writes nothing)

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    if (barrier == 1) h_nvnCommandBufferBarrier(&cb, NVN_BARRIER_ORDER_INDIRECT_DATA_BIT);
    else if (barrier == 2) {
        h_nvnCommandBufferReportCounter(&cb, NVN_COUNTER_TYPE_TIMESTAMP, base + 512);
        h_nvnCommandBufferReportValue(&cb, 42u, base + 528);
    }
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
    h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 256, base, MAXD, STRIDE);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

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

    *(uint32_t *)(pool + 16) = live;
    *(uint32_t *)pool = ~live;
    state_reset();
    memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t runs = g_mdx_runs, splits = g_mdx_splits, pre = g_mdx_pre, waits = g_mdi_waits;
    mtl_sub_begin();
    mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);   // the linear copy (nvn_rec_linear); the replay is done with it
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    int red_px = c[0] == 255 && c[1] == 0, green_px = c[0] == 0 && c[1] == 255;
    int good = done && (live ? red_px : green_px) && g_mdx_runs - runs == want_runs && g_mdx_splits - splits == want_splits && (int)(g_mdx_pre - pre) >= want_pre && g_mdi_waits == waits;
    printf("%-44s pixel=%u,%u runs=%llu (want %llu) splits=%llu (want %llu) prescans=%llu waits=%llu %s\n", name, c[0], c[1],
           (unsigned long long)(g_mdx_runs - runs), (unsigned long long)want_runs, (unsigned long long)(g_mdx_splits - splits),
           (unsigned long long)want_splits, (unsigned long long)(g_mdx_pre - pre), (unsigned long long)(g_mdi_waits - waits), good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    return good;
}

// A real fragment write produces the count after the pass-opening prescan has
// copied it. ORDER_PRIMITIVES orders that producer before the later indirect
// fetch, just as ORDER_INDIRECT_DATA does. The original argument is nonempty
// throughout: only a stale mask of the initially zero count can hide the draw.
static int run_fragment_writer(const char *name, uint8_t *pool, prog_t *prefix, prog_t *writer, prog_t *red, int barrier) {
    uint64_t base = (uint64_t)(uintptr_t)pool;
    if (prefix) { NvProg *p = serial_get(prefix->serial); p->c_sw = 0; }   // discard the earlier bookkeeping-only test's cached writer flag
    *(uint32_t *)pool = 0;
    uint32_t *indices = (void *)(pool + 64);
    indices[0] = 0; indices[1] = 1; indices[2] = 2;
    // An indexed record at offset 12 mod 16, with the ordinary NVN stride 20.
    uint32_t *rec = (void *)(pool + 268);
    rec[0] = 3; rec[1] = 1; rec[2] = 0; rec[3] = 0; rec[4] = 0;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindStorageBuffer(&cb, NVN_SHADER_STAGE_FRAGMENT, 0, base, sizeof(uint32_t));
    if (prefix) {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)prefix, 3);
        h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    }
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)writer, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferBarrier(&cb, barrier);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_INT,
                                                    base + 64, base + 268, base, 1, 20);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td];
    res_add(out); mtl_tex_init(&rt); serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t pre = g_mdx_pre, waits = g_mdi_waits;
    mtl_sub_begin(); mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    uint32_t count = *(uint32_t *)pool;
    int good = done && count == 65535 && c[0] == 255 && c[1] == 0 && g_mdx_pre > pre && g_mdi_waits == waits;
    printf("%-44s barrier=%#x count=%u pixel=%u,%u prescans=%llu waits=%llu %s\n", name, barrier, count, c[0], c[1],
           (unsigned long long)(g_mdx_pre - pre), (unsigned long long)(g_mdi_waits - waits), good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    return good;
}
// A green multi-draw, then a red one, each of MAXD records from record at[] in steps of step[], with the same count. Only record `lit` covers the target.
typedef struct { const char *name; int at[2], step[2], lit; uint32_t live; const char *want; uint64_t masks; } pair_t;
static int run_pair(const pair_t *t, int indexed, uint8_t *pool, prog_t *green, prog_t *red) {
    enum { REC = 32 };
    uint64_t base = (uint64_t)(uintptr_t)pool, ind = base + 256;
    uint32_t *indices = (void *)(pool + 64);
    indices[0] = 0; indices[1] = 1; indices[2] = 2;
    memset(pool + 256, 0, 2 * MAXD * REC);
    uint32_t *rec = (void *)(pool + 256 + t->lit * REC);
    rec[0] = 3; rec[1] = 1;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    for (int k = 0; k < 2; k++) {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)(k ? red : green), 3);
        uint64_t at = ind + (uint64_t)t->at[k] * REC;
        if (indexed) h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_INT, base + 64, at, base, MAXD, t->step[k] * REC);
        else h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, at, base, MAXD, t->step[k] * REC);
    }
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td];
    res_add(out); mtl_tex_init(&rt); serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    *(uint32_t *)(pool + 16) = t->live;
    *(uint32_t *)pool = ~t->live;
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t masks = g_mdx_draws, runs = g_mdx_runs, waits = g_mdi_waits;
    mtl_sub_begin(); mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    const char *got = c[0] == 255 && c[1] == 0 ? "red" : c[0] == 0 && c[1] == 255 ? "green" : "neither";
    int good = done && !strcmp(got, t->want) && g_mdx_draws - masks == t->masks && g_mdx_runs - runs == 1 && g_mdi_waits == waits;
    printf("%-44s %s: %s (want %s) masks=%llu (want %llu) runs=%llu waits=%llu %s\n", t->name, indexed ? "indexed" : "arrays", got, t->want, (unsigned long long)(g_mdx_draws - masks),
           (unsigned long long)t->masks, (unsigned long long)(g_mdx_runs - runs), (unsigned long long)(g_mdi_waits - waits), good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    return good;
}
// An ordinary draw opens a render pass before a large OP_MULTI_DRAW (>1,024 draws, negative stride): mdx_prescan must step into OP_MULTI_DRAW and mask the range before the pass opens (runs=1, splits=0, waits=0).
static int run_large_prescan(uint8_t *pool, prog_t *green, prog_t *red, int stride) {
    enum { BIG = 1025, REC = 32 };
    uint64_t base = (uint64_t)(uintptr_t)pool, ind = base + 256;
    memset(pool + 256, 0, BIG * REC);
    uint32_t *lit = (void *)(pool + 256);   // lowest address: index BIG-1 when stride < 0, index 0 when stride >= 0
    lit[0] = 3; lit[1] = 1;
    uint64_t first = stride < 0 ? ind + (uint64_t)(BIG - 1) * REC : ind;
    NvProg *gp = serial_get(green->serial);
    gp->c_sw = 1;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
    h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, first, base, BIG, stride);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td];
    res_add(out); mtl_tex_init(&rt); serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    *(uint32_t *)(pool + 16) = BIG;
    *(uint32_t *)pool = 0;
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t runs = g_mdx_runs, splits = g_mdx_splits, waits = g_mdi_waits;
    mtl_sub_begin(); mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    int good = done && c[0] == 255 && c[1] == 0 && g_mdx_runs - runs == 1 && g_mdx_splits - splits == 0 && g_mdi_waits == waits && !g_mdx_unknown;
    printf("large OP_MULTI_DRAW prescan stride=%-4d     pixel=%u,%u runs=%llu splits=%llu waits=%llu unk=%d %s\n", stride, c[0], c[1],
           (unsigned long long)(g_mdx_runs - runs), (unsigned long long)(g_mdx_splits - splits), (unsigned long long)(g_mdi_waits - waits), g_mdx_unknown, good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    return good;
}
// OP_UPDATE_UB strictly inside [g_mdx_lo, g_mdx_hi]:
//   mode 0 (single CB, disjoint): count at +0, records at +512 and +1024, unrelated UBO updates at +128 and +256 inside the hull must not invalidate g_mdx or split the pass (runs=1, splits=0).
//   mode 1 (two CBs, disjoint, g_mdx_stop==NULL): cb1 caches count at +0 and records at +512/+1024; cb2 updates unrelated UBO at +128 inside the hull then draws from +1024 (runs=1, splits=0).
//   mode 2 (two CBs, count overlap, g_mdx_stop==NULL): cb1 caches count=0 at +0; cb2 updates count to 1 at +0 via OP_UPDATE_UB then draws red (mdx_rng_hits must invalidate: runs=2, pixel=red).
//   mode 3 (two CBs, record overlap, g_mdx_stop==NULL): cb1 caches zeroed record at +512; cb2 writes {3,1,0,0} to +512 via OP_UPDATE_UB then draws red (mdx_rng_hits must invalidate: runs=2, pixel=red).
static int run_ub_in_hull(const char *name, uint8_t *pool, prog_t *green, prog_t *red, int mode) {
    uint64_t base = (uint64_t)(uintptr_t)pool;
    memset(pool, 0, 2048);
    uint32_t *rec1 = (void *)(pool + 512);
    uint32_t *rec2 = (void *)(pool + 1024);
    if (mode != 3) { rec1[0] = 3; rec1[1] = 1; }
    rec2[0] = 3; rec2[1] = 1;
    uint32_t ub_dummy[16] = {1, 2, 3, 4};
    uint32_t ub_one = 1;
    uint32_t ub_rec[4] = {3, 1, 0, 0};
    NvProg *gp = serial_get(green->serial);
    gp->c_sw = 1;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    uint64_t h2 = 0;
    if (mode == 0) {
        h_nvnCommandBufferUpdateUniformBuffer(&cb, base + 128, sizeof ub_dummy, 0, sizeof ub_dummy, ub_dummy);
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
        h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 512, base, MAXD, STRIDE);
        h_nvnCommandBufferUpdateUniformBuffer(&cb, base + 256, sizeof ub_dummy, 0, sizeof ub_dummy, ub_dummy);
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
        h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 1024, base, MAXD, STRIDE);
    } else if (mode == 1) {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
        h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 512, base, MAXD, STRIDE);
        h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 1024, base, MAXD, STRIDE);
    } else if (mode == 2) {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
        h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 512, base, MAXD, STRIDE);
    } else {
        h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
        h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 512, base, MAXD, STRIDE);
    }
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);
    if (mode >= 1) {
        CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
        h_nvnCommandBufferBeginRecording(&cb);
        if (mode == 1) {
            h_nvnCommandBufferUpdateUniformBuffer(&cb, base + 128, sizeof ub_dummy, 0, sizeof ub_dummy, ub_dummy);
            h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
            h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 1024, base, MAXD, STRIDE);
        } else if (mode == 2) {
            h_nvnCommandBufferUpdateUniformBuffer(&cb, base, sizeof ub_one, 0, sizeof ub_one, &ub_one);
            h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
            h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 512, base, MAXD, STRIDE);
        } else {
            h_nvnCommandBufferUpdateUniformBuffer(&cb, base + 512, sizeof ub_rec, 0, sizeof ub_rec, ub_rec);
            h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
            h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 512, base, MAXD, STRIDE);
        }
        h2 = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);
    }

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td];
    res_add(out); mtl_tex_init(&rt); serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    *(uint32_t *)(pool + 16) = (mode == 2) ? 0u : 1u;
    *(uint32_t *)pool = ~*(uint32_t *)(pool + 16);
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t runs = g_mdx_runs, splits = g_mdx_splits, waits = g_mdi_waits;
    mtl_sub_begin();
    mtl_exec((const uint8_t *)(uintptr_t)handle);
    if (h2) mtl_exec((const uint8_t *)(uintptr_t)h2);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);
    if (h2) free((void *)(uintptr_t)h2);
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    int good = done && c[0] == 255 && c[1] == 0 && g_mdi_waits == waits &&
               (mode <= 1 ? (g_mdx_runs - runs == 1 && g_mdx_splits - splits == 0) : (g_mdx_runs - runs == 2));
    printf("%-44s pixel=%u,%u runs=%llu splits=%llu waits=%llu %s\n", name, c[0], c[1],
           (unsigned long long)(g_mdx_runs - runs), (unsigned long long)(g_mdx_splits - splits), (unsigned long long)(g_mdi_waits - waits), good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    return good;
}
// Sparse indirect index buffer compaction (sib_plan / sib_plan_range / sib_copy):
// A virtual pool with an unmapped hole between [0, 64 KB) and [256 KB, 320 KB) holds u16 indices in the upper
// mapped span. Both MultiDrawElementsIndirectCount and standalone DrawElementsIndirect pass ibuf = vbase with
// firstIndex landing across the hole; GPU compaction must copy the indices and paint the target red.
static int run_sparse_ib(uint8_t *pool, prog_t *green, prog_t *red, int multi) {
    const size_t PSZ = 128u << 10, VSZ = 320u << 10, HOLE_END = 256u << 10;
    uint8_t *pmem = mmap(NULL, PSZ, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (pmem == MAP_FAILED) abort();
    memset(pmem, 0, PSZ);
    // Upper 64 KB of physical pool (mapped at vbase + 256 KB) holds triangle indices {0, 1, 2} at +64 KB
    uint16_t *ix = (uint16_t *)(pmem + 65536);
    ix[0] = 0; ix[1] = 1; ix[2] = 2;
    pool_t phys = {0}, virt = {0};
    pool_builder_t pb = {.mem = pmem, .size = PSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_PHYSICAL};
    pool_builder_t vb = {.mem = NULL, .size = VSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_VIRTUAL};
    if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)&phys, (const NVNmemoryPoolBuilder *)&pb)) abort();
    if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt, (const NVNmemoryPoolBuilder *)&vb)) abort();
    uint64_t vbase = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
    map_req mr[2] = {
        {.phys = (NVNmemoryPool *)&phys, .voff = 0, .poff = 0, .size = 65536},
        {.phys = (NVNmemoryPool *)&phys, .voff = (int64_t)HOLE_END, .poff = 65536, .size = 65536},
    };
    if (!h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&virt, 2, (const NVNmappingRequest *)mr)) abort();

    uint64_t base = (uint64_t)(uintptr_t)pool;
    uint32_t *rec = (uint32_t *)(pool + 256);
    memset(rec, 0, 4 * 20);
    // {indexCount=3, instanceCount=1, firstIndex=HOLE_END/2, baseVertex=0, baseInstance=0}
    rec[0] = 3; rec[1] = 1; rec[2] = (uint32_t)(HOLE_END / 2); rec[3] = 0; rec[4] = 0;
    *(uint32_t *)pool = 1;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
    if (multi == 1) h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 256, base, 2, 20);
    else if (multi == 2) h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 256, base, 16, 20);
    else h_nvnCommandBufferDrawElementsIndirect(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 256);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out);
    mtl_tex_init(&rt); serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t icb_before = g_mdx_icb_calls;
    mtl_sub_begin();
    mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    int want_icb = multi == 2 && mdi_icb_on();
    int got_icb = g_mdx_icb_calls > icb_before;
    int good = done && ib_is_sparse(vbase) && c[0] == 255 && c[1] == 0 && got_icb == want_icb;
    printf("%-44s pixel=%u,%u sparse=%d icb=%d %s\n",
           multi == 2 ? "sparse ibuf MultiDrawElements ICB" : multi == 1 ? "sparse ibuf MultiDrawElementsIndirectCount" : "sparse ibuf DrawElementsIndirect",
           c[0], c[1], ib_is_sparse(vbase), got_icb, good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    munmap(pmem, PSZ);
    return good;
}

// GPU ICB indexed multi-draw: tests u16 and u32 indices, firstIndex > 0, negative baseVertex,
// non-zero baseInstance, empty zero-count slot inside [0, actualCount) (cmd.reset()), and actualCount == 0.
static int run_icb_indexed(const char *name, uint8_t *pool, prog_t *green, prog_t *icb_prog, int use_u32, uint32_t live) {
    enum { N = 16, REC = 20 };
    uint64_t base = (uint64_t)(uintptr_t)pool;
    // Indices at +128: 4 dummy indices, then {3, 4, 5} so with baseVertex = -3 the vertex IDs become {0, 1, 2}.
    memset(pool + 128, 0, 128);
    if (use_u32) {
        uint32_t *ix = (uint32_t *)(pool + 128);
        ix[4] = 3; ix[5] = 4; ix[6] = 5;
    } else {
        uint16_t *ix = (uint16_t *)(pool + 128);
        ix[4] = 3; ix[5] = 4; ix[6] = 5;
    }
    // Records at +512: slot 0 empty (cmd.reset()), slot 1 draws with firstIndex=4, baseVertex=-3, baseInstance=5; slots 2..N-1 empty.
    memset(pool + 512, 0, N * REC);
    uint32_t *r1 = (uint32_t *)(pool + 512 + REC);
    r1[0] = 3; r1[1] = 1; r1[2] = 4; r1[3] = (uint32_t)(int32_t)-3; r1[4] = 5;
    *(uint32_t *)(pool + 16) = live;
    *(uint32_t *)pool = ~live;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)icb_prog, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        use_u32 ? NVN_INDEX_TYPE_UNSIGNED_INT : NVN_INDEX_TYPE_UNSIGNED_SHORT, base + 128, base + 512, base, N, REC);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out);
    mtl_tex_init(&rt); serial_put(rt.serial, out);
    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    uint64_t icb0 = g_mdx_icb_calls, draws0 = g_stat_draw;
    mtl_sub_begin();
    mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    free((void *)(uintptr_t)handle);
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    // icb_prog paints blue=(instance_id == 5 ? 255 : 0), red=255 when vertices 0,1,2 cover the screen; green paints (0,255,0).
    int want_draw = live >= 2;
    int px_ok = want_draw ? (c[0] == 255 && c[1] == 0 && c[2] == 255) : (c[0] == 0 && c[1] == 255 && c[2] == 0);
    int icb_ok = mdi_icb_on() ? (g_mdx_icb_calls - icb0 == 1 && g_stat_draw - draws0 == 2) : (g_mdx_icb_calls == icb0);
    int good = done && px_ok && icb_ok;
    printf("%-44s pixel=%u,%u,%u icb=%llu draws=%llu %s\n", name, c[0], c[1], c[2],
           (unsigned long long)(g_mdx_icb_calls - icb0), (unsigned long long)(g_stat_draw - draws0), good ? "ok" : "FAILED");
    mtl_tex_release(&rt);
    return good;
}

// ICB render pipeline unsupported fallback: when Metal refuses the supportIndirectCommandBuffers=YES pipeline
// for a shader pair (e.g. Xcode 27.3 AGX EI uniform ABI), draw_body marks the pair in g_icb_no and falls back
// to mdx_mask_range (icb=0); subsequent submissions skip ICB during prescan with zero splits.
static int run_icb_fallback(const char *name, uint8_t *pool, prog_t *green, prog_t *fb_prog) {
    enum { N = 16, REC = 20 };
    uint64_t base = (uint64_t)(uintptr_t)pool;
    memset(pool + 128, 0, 128);
    uint16_t *ix = (uint16_t *)(pool + 128);
    ix[4] = 3; ix[5] = 4; ix[6] = 5;
    memset(pool + 512, 0, N * REC);
    uint32_t *r1 = (uint32_t *)(pool + 512 + REC);
    r1[0] = 3; r1[1] = 1; r1[2] = 4; r1[3] = (uint32_t)(int32_t)-3; r1[4] = 5;
    *(uint32_t *)(pool + 16) = 3;
    *(uint32_t *)pool = ~3u;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)fb_prog, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        NVN_INDEX_TYPE_UNSIGNED_SHORT, base + 128, base + 512, base, N, REC);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out);
    mtl_tex_init(&rt); serial_put(rt.serial, out);

    // Seed g_pso_fail with the icb=1 pipeline key for fb_prog so the test exercises the rejection path
    // deterministically across all Xcode/macOS versions.
    NvProg *pr = PROG_GET(fb_prog);
    pso_key fk;
    state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    memset(&g_pass, 0, sizeof g_pass); g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm; g_pass.samples = 1;
    g_pso_icb = 1; pso_key_fill(&fk, pr->sh[0], pr->sh[1], g_pass.cfmt, 0, 0, 1, 0); g_pso_icb = 0;
    hm_put_id(&g_pso_fail, &fk, NSNull.null);

    int good = 1;
    for (int pass = 0; pass < 2; pass++) {
        uint8_t pixels[PIXELS * PIXELS * 4] = {0};
        [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
        state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
        S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
        uint64_t icb0 = g_mdx_icb_calls, sp0 = g_mdx_splits;
        mtl_sub_begin();
        mtl_exec((const uint8_t *)(uintptr_t)handle);
        int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
        [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
        const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
        const prog_t *bst[5] = {fb_prog, fb_prog, NULL, NULL, NULL};
        int pass_ok = done && c[0] == 255 && c[1] == 0 && c[2] == 255 && g_mdx_icb_calls == icb0
                      && (mdi_icb_on() ? icb_no_has_bst(bst) : 1)
                      && (pass == 0 || g_mdx_splits == sp0);
        printf("%-44s pass=%d pixel=%u,%u,%u icb=%llu splits=%llu %s\n", name, pass, c[0], c[1], c[2],
               (unsigned long long)(g_mdx_icb_calls - icb0), (unsigned long long)(g_mdx_splits - sp0), pass_ok ? "ok" : "FAILED");
        good &= pass_ok;
    }
    free((void *)(uintptr_t)handle);
    mtl_tex_release(&rt);
    return good;
}

// Sparse index buffer mixed ICB + unsupported-ICB fallback + ICB in one render pass (matches MHWilds GBuffer pass):
// Pass 0 rejects fb_prog mid-pass (splitting and running sib_plan_range + sib_copy while preserving the trailing ICB draw);
// Pass 1 prescans both ICB and non-ICB sparse ranges in one mdx_run_core call with zero splits.
static int run_icb_fallback_sparse_mixed(const char *name, uint8_t *pool, prog_t *green, prog_t *red, prog_t *fb_prog) {
    enum { PSZ = 128 * 1024, VSZ = 8 * 1024 * 1024, HOLE_END = 4 * 1024 * 1024, N = 16, REC = 20 };
    uint8_t *pmem = mmap(NULL, PSZ, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (pmem == MAP_FAILED) abort();
    uint16_t *ix = (uint16_t *)(pmem + 65536);
    ix[0] = 0; ix[1] = 1; ix[2] = 2;
    ix[4] = 3; ix[5] = 4; ix[6] = 5;
    pool_t phys = {0}, virt = {0};
    pool_builder_t pb = {.mem = pmem, .size = PSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_PHYSICAL};
    if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)&phys, (const NVNmemoryPoolBuilder *)&pb)) abort();
    pool_builder_t vb = {.mem = NULL, .size = VSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_VIRTUAL};
    if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt, (const NVNmemoryPoolBuilder *)&vb)) abort();
    uint64_t vbase = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
    map_req mr[2] = {
        {.phys = (NVNmemoryPool *)&phys, .voff = 0, .poff = 0, .size = 65536},
        {.phys = (NVNmemoryPool *)&phys, .voff = (int64_t)HOLE_END, .poff = 65536, .size = 65536},
    };
    if (!h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&virt, 2, (const NVNmappingRequest *)mr)) abort();

    uint64_t base = (uint64_t)(uintptr_t)pool;
    // Three disjoint record arrays in pool: +512 (red, ICB), +1024 (fb_prog, rejected -> fallback), +1536 (green, ICB)
    memset(pool + 512, 0, 3 * 512);
    uint32_t *r0 = (uint32_t *)(pool + 512);
    r0[0] = 3; r0[1] = 1; r0[2] = (uint32_t)(HOLE_END / 2); r0[3] = 0; r0[4] = 0;
    uint32_t *r1 = (uint32_t *)(pool + 1024 + REC);
    r1[0] = 3; r1[1] = 1; r1[2] = (uint32_t)(HOLE_END / 2) + 4; r1[3] = (uint32_t)(int32_t)-3; r1[4] = 5;
    uint32_t *r2 = (uint32_t *)(pool + 1536);
    r2[0] = 3; r2[1] = 1; r2[2] = (uint32_t)(HOLE_END / 2); r2[3] = 0; r2[4] = 0;
    *(uint32_t *)(pool + 16) = 2;
    *(uint32_t *)pool = ~2u;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 512, base, N, REC);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)fb_prog, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 1024, base, N, REC);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 1536, base, N, REC);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out);
    mtl_tex_init(&rt); serial_put(rt.serial, out);

    // Clear g_icb_no so pass 0 exercises fresh mid-pass rejection with preceding and trailing sparse ICB draws.
    g_icb_no_n = 0;
    int good = 1;
    for (int pass = 0; pass < 2; pass++) {
        uint8_t pixels[PIXELS * PIXELS * 4] = {0};
        [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
        state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
        S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
        uint64_t icb0 = g_mdx_icb_calls, sp0 = g_mdx_splits;
        mtl_sub_begin();
        mtl_exec((const uint8_t *)(uintptr_t)handle);
        int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
        [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
        const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
        uint64_t got_icb = g_mdx_icb_calls - icb0;
        uint64_t got_sp = g_mdx_splits - sp0;
        int want_icb = mdi_icb_on() ? 2 : 0;
        int pass_ok = done && ib_is_sparse(vbase) && c[0] == 0 && c[1] == 255 && c[2] == 0
                      && got_icb == (uint64_t)want_icb && (pass == 0 || got_sp == 0);
        printf("%-44s pass=%d pixel=%u,%u,%u icb=%llu splits=%llu %s\n", name, pass, c[0], c[1], c[2],
               (unsigned long long)got_icb, (unsigned long long)got_sp, pass_ok ? "ok" : "FAILED");
        good &= pass_ok;
    }
    free((void *)(uintptr_t)handle);
    mtl_tex_release(&rt);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    munmap(pmem, PSZ);
    return good;
}

// Regression test for big_can_drain_now():
//   - parked coalesced g_blit between ops (g_blit_busy == 0) MUST allow draining (gpu_read_wait closes g_blit cleanly via rp_end),
//   - actively borrowed g_blit (g_blit_busy > 0, e.g. mdx_run_core) MUST block draining,
//   - any non-g_blit local encoder (enc_c_begin, g_cb_enc != g_blit, e.g. ixc_run) MUST block draining.
static int run_big_can_drain_blit(void) {
    mtl_sub_begin();
    int idle_ok = big_can_drain_now() == 1;
    id<MTL4ComputeCommandEncoder> ce = dispatch_enc();
    int parked_ok = (ce != nil && g_blit != nil) && (big_can_drain_now() == 1);
    g_blit_busy++;
    int busy_blocked = big_can_drain_now() == 0;
    g_blit_busy--;
    int unbusy_ok = big_can_drain_now() == 1;
    enc_close_blit();
    id<MTL4ComputeCommandEncoder> local_ce = enc_c_begin();
    int local_blocked = (local_ce != nil && g_cb_enc != g_blit) && (big_can_drain_now() == 0);
    enc_c_end(local_ce);
    int closed_ok = (g_blit == nil && g_cb_enc == nil) && (big_can_drain_now() == 1);
    int done = mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error();
    int good = idle_ok && parked_ok && busy_blocked && unbusy_ok && local_blocked && closed_ok && done;
    printf("%-44s idle=%d parked=%d busy=%d local=%d closed=%d %s\n", "big_can_drain_now parked/busy/local enc",
           idle_ok, parked_ok, busy_blocked, local_blocked, closed_ok, good ? "ok" : "FAILED");
    return good;
}

// End-to-end regression test for mdx_run_core() mixing nq_plain + nrq_icb over a chunked BIG_MIN index buffer:
// mdx_run_core must promote the BIG_MIN pool cleanly before opening ce (even with parked g_blit from OP_COPY_B2B)
// instead of closing g_blit out from under ce mid-mdx_run_core.
static int run_mdx_big_promote(uint8_t *pool, prog_t *green, prog_t *icb_prog) {
    const size_t BSZ = BIG_MIN;
    uint8_t *big_mem = mmap(NULL, BSZ, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (big_mem == MAP_FAILED) return 0;
    NVNmemoryPool big_pool = {0};
    pool_builder_t bb = {.mem = big_mem, .size = BSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    if (!h_nvnMemoryPoolInitialize(&big_pool, (const NVNmemoryPoolBuilder *)&bb)) {
        munmap(big_mem, BSZ);
        return 0;
    }
    uint64_t big_base = (uint64_t)(uintptr_t)big_mem;
    uint16_t *ix = (uint16_t *)(big_mem + 128);
    ix[4] = 3; ix[5] = 4; ix[6] = 5;
    // Create an initial chunk so big_pool has active chunks (requiring big_promote drain on MTL_LEN_UNKNOWN).
    void *cb_tmp = NULL; uint64_t co_tmp = 0, cg_tmp = 0;
    int chunked_before = mtl_gpu_addr(big_base, 64, &cb_tmp, &co_tmp, &cg_tmp) &&
                         atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed) > 0;

    enum { N = 16, REC = 20 };
    uint64_t base = (uint64_t)(uintptr_t)pool;
    // Plain indirect arrays draw record (goes to nq_plain, opening ce first if not pre-promoted)
    uint32_t *plain_rec = (uint32_t *)(pool + 256);
    plain_rec[0] = 3; plain_rec[1] = 1; plain_rec[2] = 0; plain_rec[3] = 0;
    // Indexed multi-draw record (goes to nrq_icb, reading index buffer from big_base + 128)
    memset(pool + 512, 0, N * REC);
    uint32_t *r1 = (uint32_t *)(pool + 512 + REC);
    r1[0] = 3; r1[1] = 1; r1[2] = 4; r1[3] = (uint32_t)(int32_t)-3; r1[4] = 5;
    *(uint32_t *)(pool + 16) = 3;
    *(uint32_t *)pool = ~3u;

    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferMultiDrawArraysIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, base + 256, base, 1, 16);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)icb_prog, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        NVN_INDEX_TYPE_UNSIGNED_SHORT, big_base + 128, base + 512, base, N, REC);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out);
    mtl_tex_init(&rt); serial_put(rt.serial, out);

    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    mtl_sub_begin();
    mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    int promoted = atomic_load_explicit(&g_big_chunked_n, memory_order_relaxed) == 0;
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    int good = chunked_before && done && (!mdi_icb_on() || promoted) && g_blit_busy == 0 && c[0] == 255 && c[1] == 0 && c[2] == 255;
    printf("%-44s chunked=%d promoted=%d pixel=%u,%u,%u %s\n", "mdx_run_core promotes BIG_MIN IB before ce",
           chunked_before, promoted, c[0], c[1], c[2], good ? "ok" : "FAILED");

    free((void *)(uintptr_t)handle);
    mtl_tex_release(&rt);
    h_nvnMemoryPoolFinalize(&big_pool);
    mtl_drain();
    munmap(big_mem, BSZ);
    return good;
}

// Regression test for chunked parallel sib_copy (count > SIB_CHUNK = 8192) across multiple sparse pages with aligned 16-bit and 32-bit indices.
static int run_sib_chunked(const char *name, uint8_t *pool, prog_t *green, prog_t *red, int use_u32) {
    const size_t PSZ = 512 * 1024;
    const size_t HOLE_END = 128 * 1024;
    const size_t VSZ = 512 * 1024;
    const uint32_t CNT = 12288;   // > SIB_CHUNK (8192): splits across 2 threadgroups in sib_copy
    uint8_t *pmem = mmap(NULL, PSZ, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (pmem == MAP_FAILED) return 0;
    memset(pmem, 0, PSZ);
    pool_t phys = {0}, virt = {0};
    pool_builder_t pb = {.mem = pmem, .size = PSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_PHYSICAL};
    pool_builder_t vb = {.mem = NULL, .size = VSZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_VIRTUAL};
    if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)&phys, (const NVNmemoryPoolBuilder *)&pb)
        || !h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt, (const NVNmemoryPoolBuilder *)&vb)) {
        munmap(pmem, PSZ);
        return 0;
    }
    map_req mr[2] = {
        {.phys = (NVNmemoryPool *)&phys, .voff = 0, .poff = 0, .size = 64 * 1024},
        {.phys = (NVNmemoryPool *)&phys, .voff = (int64_t)HOLE_END, .poff = 64 * 1024, .size = 128 * 1024},
    };
    if (!h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&virt, 2, (const NVNmappingRequest *)mr)) {
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys); munmap(pmem, PSZ);
        return 0;
    }
    uint64_t vbase = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
    // Populate CNT indices starting at HOLE_END across >6 sparse pages; only the final 3 indices (in chunk #2, >= 8192) form a visible fullscreen triangle (0, 1, 2).
    if (use_u32) {
        uint32_t *idx = (uint32_t *)(pmem + 64 * 1024);
        for (uint32_t k = 0; k < CNT - 3; k++) idx[k] = 0;   // degenerate triangles
        idx[CNT - 3] = 0; idx[CNT - 2] = 1; idx[CNT - 1] = 2;
    } else {
        uint16_t *idx = (uint16_t *)(pmem + 64 * 1024);
        for (uint32_t k = 0; k < CNT - 3; k++) idx[k] = 0;
        idx[CNT - 3] = 0; idx[CNT - 2] = 1; idx[CNT - 1] = 2;
    }
    uint64_t base = (uint64_t)(uintptr_t)pool;
    uint32_t *r0 = (uint32_t *)(pool + 512);
    r0[0] = CNT; r0[1] = 1; r0[2] = (uint32_t)(HOLE_END / (use_u32 ? 4u : 2u)); r0[3] = 0; r0[4] = 0;
    *(uint32_t *)(pool + 16) = 1;
    *(uint32_t *)pool = 0;

    static uint8_t storage[64 * 1024];
    NVNcommandBuffer cb = {0};
    CB(&cb)->cur = storage; CB(&cb)->end = storage + sizeof storage;
    h_nvnCommandBufferBeginRecording(&cb);
    h_nvnCommandBufferCopyBufferToBuffer(&cb, base + 16, base, sizeof(uint32_t), 0);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)green, 3);
    h_nvnCommandBufferDrawArrays(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
    h_nvnCommandBufferBindProgram(&cb, (const NVNprogram *)red, 3);
    h_nvnCommandBufferMultiDrawElementsIndirectCount(&cb, NVN_DRAW_PRIMITIVE_TRIANGLES,
        use_u32 ? NVN_INDEX_TYPE_UNSIGNED_INT : NVN_INDEX_TYPE_UNSIGNED_SHORT, vbase, base + 512, base, 1, 20);
    uint64_t handle = (uintptr_t)nvn_rec_linear(h_nvnCommandBufferEndRecording(&cb), NULL);

    tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = PIXELS, .height = PIXELS, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *td = tex_desc(&rt, 0); td.storageMode = MTLStorageModeShared;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:td]; res_add(out);
    mtl_tex_init(&rt); serial_put(rt.serial, out);

    uint8_t pixels[PIXELS * PIXELS * 4] = {0};
    [out replaceRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0 withBytes:pixels bytesPerRow:PIXELS * 4];
    state_reset(); memset(&R, 0, sizeof R); R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt;
    S.ds.dt = S.ds.dw = S.ds.st = 0; S.poly.cull = 0; S.color.blend_en = 0; S.chmask.mask = 0xffff;
    mtl_sub_begin();
    mtl_exec((const uint8_t *)(uintptr_t)handle);
    int done = mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error();
    [out getBytes:pixels bytesPerRow:PIXELS * 4 fromRegion:MTLRegionMake2D(0, 0, PIXELS, PIXELS) mipmapLevel:0];
    const uint8_t *c = &pixels[((PIXELS / 2) * PIXELS + PIXELS / 2) * 4];
    int good = done && ib_is_sparse(vbase) && c[0] == 255 && c[1] == 0;
    printf("%-44s pixel=%u,%u sparse=%d %s\n", name, c[0], c[1], ib_is_sparse(vbase), good ? "ok" : "FAILED");

    free((void *)(uintptr_t)handle);
    mtl_tex_release(&rt);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    munmap(pmem, PSZ);
    return good;
}

int main(void) {
    @autoreleasepool {
        mtl_init();
        NSError *err = nil;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
                                                          "vertex float4 v(uint i [[vertex_id]]){const float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)};return float4(p[i%3],0,1);}\n"
                                                          "struct VOut { float4 pos [[position]]; float4 col; };\n"
                                                          "vertex VOut vi(uint i [[vertex_id]], uint inst [[instance_id]]){const float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)};"
                                                          "VOut o; o.pos = (i < 3u) ? float4(p[i],0,1) : float4(2,2,0,1); o.col = float4(1, 0, inst == 5u ? 1.0 : 0.0, 1); return o;}\n"
                                                          "fragment float4 g(){return float4(0,1,0,1);}\nfragment float4 r(){return float4(1,0,0,1);}\n"
                                                          "fragment float4 fi(VOut in [[stage_in]]){return in.col;}\n"
                                                          "struct Args { device atomic_uint *count [[id(0)]]; };\n"
                                                          "fragment float4 w(constant Args &a [[buffer(0)]]) { atomic_store_explicit(a.count,65535u,memory_order_relaxed); return float4(0,1,0,1); }"
                                                 options:nil
                                                   error:&err];
        if (!lib) {
            fprintf(stderr, "%s\n", err.localizedDescription.UTF8String);
            return 2;
        }
        size_t bytes = 64 * 1024;
        uint8_t *pool = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        if (pool == MAP_FAILED) return 2;
        NVNmemoryPool physical;
        pool_builder_t builder = {.mem = pool, .size = bytes, .flags = 0x24};
        if (!h_nvnMemoryPoolInitialize(&physical, (const NVNmemoryPoolBuilder *)&builder)) return 2;
        prog_t pg[5];
        const char *vert[5] = {"v", "v", "v", "vi", "vi"};
        const char *frag[5] = {"g", "r", "w", "fi", "fi"};
        for (int k = 0; k < 5; k++) {
            NvProg *pr = [NvProg new];
            pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
            pr->sh[0]->fn = [lib newFunctionWithName:@(vert[k])];
            pr->sh[1]->fn = [lib newFunctionWithName:@(frag[k])];
            pr->sh[1]->stage = 1; pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 1;
            if (k == 2) {
                pr->sh[1]->rf.nb = 1;
                pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
                pr->sh[1]->ae = [pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
                pr->sh[1]->arg_len = pr->sh[1]->ae.encodedLength;
            }
            pg[k] = (prog_t){.serial = nvn_new_serial()};
            serial_put(pg[k].serial, pr);
        }
        int failures = 0;
        // No multi-draw met yet: no scan ahead, and the multi-draw's copy splits the pass the ordinary draw opened
        failures += !run("first multi-draw: split", pool, &pg[0], &pg[1], 0, 0, 1, 1, 1, 0);
        failures += !run("pass opened by an ordinary draw: no split", pool, &pg[0], &pg[1], 0, 0, 1, 1, 0, 1);
        failures += !run("count 0: the ordinary draw only", pool, &pg[0], &pg[1], 0, 0, 0, 1, 0, 1);
        failures += !run("indirect barrier, no shader write: no split", pool, &pg[0], &pg[1], 1, 0, 1, 1, 0, 1);
        failures += !run("indirect barrier after a shader write: copy", pool, &pg[0], &pg[1], 1, 1, 1, 2, 0, 1);
        failures += !run("shader write, no barrier: no split", pool, &pg[0], &pg[1], 0, 1, 1, 1, 0, 1);
        failures += !run("counter/value report between draws: no split", pool, &pg[0], &pg[1], 2, 0, 1, 1, 0, 1);
        failures += !run_fragment_writer("fragment count + indirect barrier", pool, NULL, &pg[2], &pg[1], NVN_BARRIER_ORDER_INDIRECT_DATA_BIT);
        failures += !run_fragment_writer("fragment count + primitive barrier", pool, NULL, &pg[2], &pg[1], NVN_BARRIER_ORDER_PRIMITIVES_BIT);
        failures += !run_fragment_writer("fragment count + game barrier 0x21", pool, NULL, &pg[2], &pg[1], NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_INVALIDATE_SHADER_BIT);
        failures += !run_fragment_writer("later fragment writer + primitive barrier", pool, &pg[0], &pg[2], &pg[1], NVN_BARRIER_ORDER_PRIMITIVES_BIT);
        static const pair_t pairs[] = {
            {"the same records twice: one mask each", {0, 0}, {1, 1}, 1, 2, "red", MAXD},
            {"the second call starts one record later", {0, 1}, {1, 1}, 1, 1, "red", 2 * MAXD},
            {"the second call starts one record earlier", {1, 0}, {1, 1}, 1, 1, "green", 2 * MAXD},
            {"up, then down over the same records", {0, MAXD - 1}, {1, -1}, MAXD - 1, 1, "red", 2 * MAXD},
            {"stride zero: one mask per index", {0, 0}, {0, 0}, 0, 1, "red", MAXD},
        };
        for (size_t k = 0; k < sizeof pairs / sizeof *pairs; k++)
            for (int indexed = 0; indexed < 2; indexed++) failures += !run_pair(&pairs[k], indexed, pool, &pg[0], &pg[1]);
        failures += !run_large_prescan(pool, &pg[0], &pg[1], 32);
        failures += !run_large_prescan(pool, &pg[0], &pg[1], -32);
        failures += !run_large_prescan(pool, &pg[0], &pg[1], 0);
        failures += !run_ub_in_hull("disjoint OP_UPDATE_UB in hull: no split", pool, &pg[0], &pg[1], 0);
        failures += !run_ub_in_hull("2-CB disjoint OP_UPDATE_UB in hull", pool, &pg[0], &pg[1], 1);
        failures += !run_ub_in_hull("2-CB overlapping OP_UPDATE_UB on count", pool, &pg[0], &pg[1], 2);
        failures += !run_ub_in_hull("2-CB overlapping OP_UPDATE_UB on record", pool, &pg[0], &pg[1], 3);
        failures += !run_sparse_ib(pool, &pg[0], &pg[1], 1);
        failures += !run_sparse_ib(pool, &pg[0], &pg[1], 2);
        failures += !run_sparse_ib(pool, &pg[0], &pg[1], 0);
        failures += !run_icb_indexed("ICB u16 firstIdx+negBaseV+baseInst", pool, &pg[0], &pg[3], 0, 3);
        failures += !run_icb_indexed("ICB u32 firstIdx+negBaseV+baseInst", pool, &pg[0], &pg[3], 1, 3);
        failures += !run_icb_indexed("ICB u16 actualCount == 0", pool, &pg[0], &pg[3], 0, 0);
        failures += !run_icb_fallback("ICB unsupported fallback + prescan", pool, &pg[0], &pg[4]);
        failures += !run_icb_fallback_sparse_mixed("ICB fallback sparse mixed pass", pool, &pg[0], &pg[1], &pg[4]);
        failures += !run_big_can_drain_blit();
        failures += !run_mdx_big_promote(pool, &pg[0], &pg[3]);
        failures += !run_sib_chunked("chunked sib_copy u16 (>SIB_CHUNK)", pool, &pg[0], &pg[1], 0);
        failures += !run_sib_chunked("chunked sib_copy u32 (>SIB_CHUNK)", pool, &pg[0], &pg[1], 1);
        for (int k = 0; k < 5; k++) serial_del(pg[k].serial);
        h_nvnMemoryPoolFinalize(&physical);
        mtl_drain();
        munmap(pool, bytes);
        return failures != 0;
    }
}
