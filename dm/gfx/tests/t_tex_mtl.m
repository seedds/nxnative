// Standalone CPU-only unit test for Layer 2 nvn_tex_mtl.m (linked with Layer 0 nvn_device.m,
// Layer 1 nvn_owner.m + nvn_mem.m, nvn_dirty.c, nvn_tex.c, nvn_fmt_mtl.c, nvn_deswizzle.c, and crash.c —
// no nvn_mtl.m, no nvn_shader.m, no hle_nvn.c, no Metal GPU).
// Verifies zero reverse link-time dependencies on Layers 3-4 or peer nvn_shader.m, downward runtime hook
// dispatch, format/pixel/row helpers, pfv latch, shape/pair predicates, packaged-texture edge snapshots &
// OOM allocator hook, GPU-written storage spans (gws), and CPU-written texture tracking.
#import "../nvn/nvn_tex_mtl.h"
#include "../nvn/nvn_dirty.h"
#include "../../host/dm.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

// Minimal host / crash / hle_nvn sparse stubs for standalone linking without hle_nvn.c or nvn_mtl.m.
module_t *g_mod;
int g_nmod;
module_t *module_of(const void *p) { (void)p; return NULL; }
void crash_install(void);
int dm_guest_file_active(void) { return 0; }
int dm_sdk_ounce(void) { return 0; }
_Atomic uint64_t g_nvn_vp_gen;
int nvn_flushed(const void *p, uint64_t n) { (void)p; (void)n; return 0; }
int nvn_sparse_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
int nvn_sparse_read_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
int nvn_sparse_pool(const void *pool) { (void)pool; return 0; }
uint64_t nvn_sparse_gen(void) { return 0; }
uint64_t nvn_sparse_shadow_gen(void) { return 0; }
int nvn_sparse_shadow_since(const void *pool, uint64_t a, uint64_t n, uint64_t stamp) { (void)pool; (void)a; (void)n; (void)stamp; return 0; }
int nvn_sparse_pages(const void *pool, uint64_t a, uint64_t n, const uint8_t **out) { (void)pool; (void)a; (void)n; (void)out; return 0; }
int nvn_sparse_dirty_info(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp, uint32_t out[5]) { (void)pool; (void)a; (void)n; (void)gen; (void)stamp; (void)out; return 0; }
int nvn_sparse_mapped(const void *pool, uint64_t a, uint64_t n) { (void)pool; (void)a; (void)n; return 0; }
uint64_t nvn_sparse_copy(const void *pool, void *dst, uint64_t a, uint64_t n) { (void)pool; (void)dst; (void)a; (void)n; return 0; }
int nvn_sparse_tile_state(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp) { (void)pool; (void)a; (void)n; (void)gen; (void)stamp; return 0; }
const uint8_t *nvn_sparse_tile_phys(const void *pool, uint64_t a) { (void)pool; (void)a; return NULL; }
uint64_t nvn_sparse_log_seq(const void *pool) { (void)pool; return 0; }
int nvn_sparse_log_read(const void *pool, uint64_t *seq, uint64_t (*out)[2], int max) { (void)pool; (void)seq; (void)out; (void)max; return 0; }
void nvn_sparse_protect_tile(const void *pool, uint64_t a, uint64_t n) { (void)pool; (void)a; (void)n; }

static int checks, failed;
#define CHECK(label, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static uint64_t g_stub_sub = 42;
static int g_vc_freed, g_linear_fit_calls, g_alias_calls, g_gpu_wait_calls;
static uint64_t stub_sub_serial(void) { return g_stub_sub; }
static void stub_vc_free(void *p) { (void)p; g_vc_freed++; }
static int stub_linear_fit_exact(const tex_t *t) { (void)t; g_linear_fit_calls++; return 0; }
static int stub_alias_shared(const tex_t *t) { (void)t; g_alias_calls++; return 0; }
static void stub_gpu_wait_tex(const tex_t *t) { (void)t; g_gpu_wait_calls++; }

static int g_edge_fail_at, g_edge_alloc_calls;
static void *stub_edge_malloc(size_t n) {
    g_edge_alloc_calls++;
    if (g_edge_fail_at && g_edge_alloc_calls == g_edge_fail_at) return NULL;
    return malloc(n);
}
static void stub_edge_free(void *p) { free(p); }

int main(void) { @autoreleasepool {
    crash_install();
    // 1. Runtime hooks: sparse_checked, linear_storage_ok, and NvPkg dealloc dispatch downward hooks.
    nvn_tex_hooks hooks = {
        .sub_serial = stub_sub_serial,
        .vc_set_free = stub_vc_free,
        .linear_fit_exact = stub_linear_fit_exact,
        .alias_shared = stub_alias_shared,
        .gpu_write_wait_tex = stub_gpu_wait_tex,
    };
    nvn_tex_set_runtime_hooks(&hooks);

    {
        NvPkg *pk = [NvPkg new];
        pk->sub = 42;
        pk->own = nvn_dirty_own_writes();
        CHECK("sparse_checked matches sub_serial hook", sparse_checked(pk) == 1);
        g_stub_sub = 43;
        CHECK("sparse_checked detects sub_serial advance", sparse_checked(pk) == 0);
        pk->tex_views = (vc_set *)(uintptr_t)0x10;
        pk->sample_views = (vc_set *)(uintptr_t)0x20;
    }
    CHECK("NvPkg dealloc invokes vc_set_free hook for both view caches", g_vc_freed == 2);

    // 2. Format, pixel-format-view, and row-conversion helpers.
    CHECK("fmt_compressed classifies BCn/ASTC vs RGBA8", fmt_compressed(NVN_FORMAT_RGBA_DXT1) && fmt_compressed(NVN_FORMAT_RGBA_ASTC_4x4) && !fmt_compressed(NVN_FORMAT_RGBA8));
    CHECK("fmt_depth classifies depth/stencil formats", fmt_depth(NVN_FORMAT_DEPTH32F) && fmt_depth(NVN_FORMAT_DEPTH24_STENCIL8) && !fmt_depth(NVN_FORMAT_RGBA8));
    CHECK("pf_srgb_linear and pf_is_srgb_pair handle RGBA8/BGRA8 pairs",
          pf_srgb_linear(MTLPixelFormatRGBA8Unorm_sRGB) == MTLPixelFormatRGBA8Unorm &&
          pf_is_srgb_pair(MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGBA8Unorm_sRGB) &&
          !pf_is_srgb_pair(MTLPixelFormatRGBA8Unorm, MTLPixelFormatBGRA8Unorm_sRGB));
    CHECK("tex_need_pfv distinguishes same/sRGB-pair vs cross-format",
          !tex_need_pfv(MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGBA8Unorm) &&
          !tex_need_pfv(MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGBA8Unorm_sRGB) &&
          tex_need_pfv(MTLPixelFormatRGBA8Unorm, MTLPixelFormatR32Uint));
    CHECK("mtl_pf_bytes returns exact texel byte sizes",
          mtl_pf_bytes(MTLPixelFormatR8Unorm) == 1 && mtl_pf_bytes(MTLPixelFormatRGBA8Unorm) == 4 &&
          mtl_pf_bytes(MTLPixelFormatRGBA32Float) == 16 && mtl_pf_bytes(MTLPixelFormatInvalid) == 0);

    // Pixel-format-view latch.
    CHECK("pfv_latched starts clear", !pfv_latched(MTLPixelFormatR32Uint, MTLTextureType2D));
    pfv_latch_add(MTLPixelFormatR32Uint, MTLTextureType2D);
    pfv_latch_add(MTLPixelFormatR32Uint, MTLTextureType2D); // dedup
    CHECK("pfv_latch_add records unique entry", pfv_latched(MTLPixelFormatR32Uint, MTLTextureType2D) && atomic_load(&g_pfv_latch_n) == 1);

    // RB swap, RGB3 expand/pack, linear_copy_row, mem_any.
    uint16_t rgb565[2] = { 0xF800u, 0x001Fu };
    rb_swap_rows((uint8_t *)rgb565, sizeof(rgb565), 1, 1, sizeof(rgb565), sizeof(rgb565), rb_packed_shift(NVN_FORMAT_RGB565));
    CHECK("rb_swap_rows exchanges red and blue in RGB565", rgb565[0] == 0x001Fu && rgb565[1] == 0xF800u);

    uint8_t rgb3_buf[8] = { 10, 20, 30, 40, 50, 60, 0, 0 };
    rgb3_expand_rows(rgb3_buf, 2, 1, 1, 8, 8, rgb3_comp_bytes(NVN_FORMAT_RGB8), rgb3_alpha_bits(NVN_FORMAT_RGB8));
    CHECK("rgb3_expand_rows expands RGB8 -> RGBA8 with 0xFF alpha",
          rgb3_buf[0] == 10 && rgb3_buf[1] == 20 && rgb3_buf[2] == 30 && rgb3_buf[3] == 0xFF &&
          rgb3_buf[4] == 40 && rgb3_buf[5] == 50 && rgb3_buf[6] == 60 && rgb3_buf[7] == 0xFF);
    uint8_t rgb3_packed[6] = {0};
    rgb3_pack_rows(rgb3_packed, 6, 6, rgb3_buf, 8, 8, 2, 1, 1, 1);
    CHECK("rgb3_pack_rows packs RGBA8 -> RGB8 round-trip",
          rgb3_packed[0] == 10 && rgb3_packed[2] == 30 && rgb3_packed[3] == 40 && rgb3_packed[5] == 60);

    uint8_t src_row[4] = { 1, 2, 3, 4 }, dst_row[6] = { 9, 9, 9, 9, 9, 9 };
    linear_copy_row(dst_row, src_row, sizeof(src_row), 2, sizeof(dst_row));
    CHECK("linear_copy_row clamps source and zero-pads tail",
          dst_row[0] == 3 && dst_row[1] == 4 && dst_row[2] == 0 && dst_row[5] == 0);
    uint8_t zeros[16] = {0};
    CHECK("mem_any detects zero vs non-zero buffers", !mem_any(zeros, sizeof(zeros)) && mem_any(src_row, sizeof(src_row)));

    // 3. tex_lsize and shape/pair predicates.
    const size_t pg = (size_t)getpagesize();
    uint8_t *pool_mem = mmap(NULL, pg * 4, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK("mmap test pool succeeded", pool_mem != MAP_FAILED);
    memset(pool_mem, 0x5Au, pg * 4);
    pool_t p = { .mem = pool_mem, .size = pg * 4, .flags = 0 };
    nvn_dirty_add_range(pool_mem, pg * 4);

    tex_t td = {0};
    td.pool = &p;
    td.d.flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE;
    td.d.target = NVN_TEXTURE_TARGET_2D;
    td.d.format = NVN_FORMAT_RGBA8;
    td.d.width = 64; td.d.height = 32; td.d.depth = 1; td.d.levels = 1; td.d.samples = 1;
    uint32_t lw = 0, lh = 0, lz = 0;
    tex_lsize(&td, 2, &lw, &lh, &lz);
    CHECK("tex_lsize halves 2D mip extents down to >= 1", lw == 16 && lh == 8 && lz == 1);
    CHECK("image_shape/family_shape accept 2D compressible texture",
          image_shape(&td) && family_shape(&td) && !pair_shape(&td));
    pool_t p_gpu = { .mem = pool_mem, .size = pg * 4, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS };
    tex_t td_gpu = td;
    td_gpu.pool = &p_gpu;
    CHECK("pair_shape accepts 2D texture in CPU_NO_ACCESS pool", pair_shape(&td_gpu));
    nvn_texdesc ms4 = td.d;
    ms4.target = NVN_TEXTURE_TARGET_2D_MULTISAMPLE;
    ms4.width = 32; ms4.height = 16; ms4.samples = 4;
    CHECK("pair_of matches 4x MSAA and 2x-extent single-sample storage pair", pair_of(&ms4, &td.d));

    // 4. Packaged-texture edge snapshots + testable edge allocator OOM hook.
    tex_t pt = td;
    pt.d.flags = 0;
    pt.mem = pool_mem + 128;              // unaligned start inside first page
    pt.L.size = pg * 2 + 256;             // spans edge0 (page 0), whole middle page 1, edge1 (page 2)
    pt.serial = 9001;

    NvPkg *epk = [NvPkg new];
    epk->span = nvn_dirty_span(pt.mem, pt.L.size);
    epk->stamp = nvn_dirty_now();
    nvn_tex_set_edge_alloc(stub_edge_malloc, stub_edge_free);
    g_edge_fail_at = 2;                   // fail second edge allocation -> atomic OOM cleanup
    g_edge_alloc_calls = 0;
    pkg_edges_take(epk, &pt);
    CHECK("pkg_edges_take cleans up both edges on partial OOM", epk->edge[0] == NULL && epk->edge[1] == NULL && epk->stored == 0 && atomic_load(&g_pkg_edge_bytes) == 0);

    g_edge_fail_at = 0;
    g_edge_alloc_calls = 0;
    pkg_edges_take(epk, &pt);
    CHECK("pkg_edges_take snapshots both edge slices", epk->edge[0] != NULL && epk->edge[1] != NULL && epk->edge_n[0] == pg - 128 && epk->edge_n[1] == 384);
    CHECK("pkg_edges_clean returns 1 when edges match", pkg_edges_clean(epk, &pt) == 1);
    pool_mem[128] ^= 0xFFu;
    CHECK("pkg_edges_clean returns 0 after edge byte mutation", pkg_edges_clean(epk, &pt) == 0);
    pkg_edges_drop(epk);
    CHECK("pkg_edges_drop releases edge memory accounting", atomic_load(&g_pkg_edge_bytes) == 0);
    nvn_tex_set_edge_alloc(NULL, NULL);

    // 5. GPU-written storage spans (gws) and CPU-written texture tracking.
    uintptr_t base = (uintptr_t)pool_mem;
    pthread_mutex_lock(&g_gws_mu);
    gws_set(base, base + pg);
    gws_set(base + pg, base + pg * 2);
    pthread_mutex_unlock(&g_gws_mu);
    CHECK("gws_set merges adjacent spans and gws_owned covers written pages", gws_owned(base, base + pg * 2) && !gws_owned(base + pg * 2, base + pg * 3));
    gws_drop_range(base, base + pg);
    CHECK("gws_drop_range trims prefix span", !gws_owned(base, base + pg) && gws_owned(base + pg, base + pg * 2));
    gws_drop_pool(&p);
    CHECK("gws_drop_pool clears pool spans", !gws_owned(base + pg, base + pg * 2));

    // CPU-written texture tracking (retired when serial is not in live own table).
    tex_t ct = pt;
    ct.serial = 9002;
    mtl_tex_cpu_written(&ct);
    CHECK("mtl_tex_cpu_written tracks serial and tex_cpu_written finds it", tex_cpu_written(&ct) && mtl_cpu_tex_count() == 0);
    cpu_tex_drop_pool(&p);
    CHECK("cpu_tex_drop_pool clears pool CPU-written entries", !tex_cpu_written(&ct) && mtl_cpu_tex_count() == 0);

    // linear_storage_ok + mtl_tex_linear_cpu_written (dispatches linear_fit_exact) + tex_cpu_content (dispatches gpu_write_wait_tex).
    tex_t lt = pt;
    lt.serial = 9003;
    lt.d.flags = NVN_TEXTURE_FLAGS_LINEAR;
    lt.L.size = pg;
    CHECK("linear_storage_ok accepts plain linear texture", linear_storage_ok(&lt) == 1);
    mtl_tex_linear_cpu_written(&lt);
    CHECK("mtl_tex_linear_cpu_written dispatches linear_fit_exact hook and marks CPU-written", g_linear_fit_calls == 1 && tex_cpu_written(&lt));
    CHECK("tex_cpu_content dispatches gpu_write_wait_tex hook", tex_cpu_content(&pt) == 1 && g_gpu_wait_calls == 1);
    cpu_tex_drop_pool(&p);

    nvn_dirty_remove_range(pool_mem);
    munmap(pool_mem, pg * 4);
    nvn_tex_set_runtime_hooks(NULL);

    printf("t_tex_mtl: %d/%d checks passed\n", checks - failed, checks);
    return failed ? 1 : 0;
} }
