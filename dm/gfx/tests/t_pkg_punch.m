// Tests for NvPkg guest page punching, async-signal-safe fault resurrection,
// shared nvn_pkg_residency state machine, syscall read guard, nvnMemoryPoolFinalize
// RW reclaim, and bit-exact nvn_swizzle roundtrips across GPU texture formats.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#include <mach/mach.h>
#include <mach/task_info.h>
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>

void *front_metal_layer(void) { return NULL; }
void crash_install(void);
void crash_thread_init(void);
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

// Strong implementations matching dm/host/hle_svc.c anonymous paths
// (overriding the weak no-ops in t_host_stubs.c so real kernel reclaim runs).
int dm_guest_reclaim_punch(uintptr_t lo, size_t len) {
    if (!len) return 0;
    size_t pg = (size_t)getpagesize();
    if ((lo & (pg - 1)) || (len & (pg - 1))) return -1;
    void *r = mmap((void *)lo, len, PROT_NONE, MAP_PRIVATE | MAP_ANON | MAP_FIXED, -1, 0);
    return r == (void *)lo ? 0 : -1;
}

int dm_guest_reclaim_rw(uintptr_t lo, size_t len) {
    if (!len) return 0;
    size_t pg = (size_t)getpagesize();
    if ((lo & (pg - 1)) || (len & (pg - 1))) return -1;
    return madvise((void *)lo, len, MADV_FREE_REUSABLE) == 0 ? 0 : -1;
}

int dm_guest_file_backing(uintptr_t addr, int *fd_out, off_t *off_out) {
    (void)addr;
    if (fd_out) *fd_out = -1;
    if (off_out) *off_out = 0;
    return 0;
}

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
#define P(name) ((NVNT_##name)proc(#name))
#ifndef NVN_TRUE
#define NVN_TRUE 1
#define NVN_FALSE 0
#endif

static PFNNVNDEVICEGETPROCADDRESSPROC gpa;
static NVNdevice g_nvn_dev;

static void *proc(const char *n) {
    void *p = (void *)gpa(&g_nvn_dev, n);
    if (!p) { fprintf(stderr, "FAIL: lookup %s\n", n); exit(1); }
    return p;
}

static uint64_t get_phys_footprint(void) {
    task_vm_info_data_t info;
    mach_msg_type_number_t cnt = TASK_VM_INFO_COUNT;
    if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&info, &cnt) != KERN_SUCCESS) return 0;
    return (uint64_t)info.phys_footprint;
}

static size_t count_resident_pages(const void *addr, size_t len) {
    size_t pg = (size_t)getpagesize();
    size_t npages = (len + pg - 1) / pg;
    char *vec = malloc(npages ? npages : 1);
    if (!vec) return 0;
    memset(vec, 0, npages);
    if (mincore((const void *)addr, len, vec) != 0) {
        free(vec);
        return (size_t)-1;
    }
    size_t res = 0;
    for (size_t i = 0; i < npages; i++) {
        if (vec[i] & MINCORE_INCORE) res++;
    }
    free(vec);
    return res;
}

static uint32_t xorshift32(uint32_t *s) {
    uint32_t x = *s;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *s = x;
    return x;
}

static void fill_prng(uint8_t *dst, size_t len, uint32_t seed) {
    uint32_t s = seed ? seed : 0x12345678u;
    size_t i = 0;
    while (i + 4 <= len) {
        uint32_t v = xorshift32(&s);
        memcpy(dst + i, &v, 4);
        i += 4;
    }
    while (i < len) {
        dst[i] = (uint8_t)(xorshift32(&s) & 0xFFu);
        i++;
    }
}

// Fill valid non-NaN linear texels/blocks for each tested NVN format
static void fill_format_linear(int fmt, uint8_t *lin, size_t slice_bytes, uint32_t rows, size_t pitch, uint32_t w, uint32_t h, uint32_t seed) {
    (void)slice_bytes;
    uint32_t s = seed ? seed : 0x9E3779B9u;
    if (fmt == NVN_FORMAT_R32F) {
        for (uint32_t y = 0; y < rows; y++) {
            float *row = (float *)(lin + (size_t)y * pitch);
            for (uint32_t x = 0; x < w; x++) {
                uint32_t r = xorshift32(&s);
                row[x] = (float)(1u + (r & 0x3FFu)) * 0.25f - 64.0f; // finite exact floats
            }
        }
    } else if (fmt == NVN_FORMAT_BPTC_UNORM) {
        // Mode 6 BC7 blocks: bit 6 set (byte 0 bit 6 = 0x40), bits 0..5 = 0 -> valid 4-endpoint/p-bit mode 6
        for (uint32_t y = 0; y < rows; y++) {
            uint8_t *row = lin + (size_t)y * pitch;
            uint32_t bx = (w + 3u) / 4u;
            for (uint32_t x = 0; x < bx; x++) {
                uint8_t *blk = row + (size_t)x * 16u;
                fill_prng(blk, 16, xorshift32(&s));
                blk[0] = (blk[0] & 0x80u) | 0x40u;
            }
        }
    } else if (fmt == NVN_FORMAT_RGBA_ASTC_4x4) {
        // Valid ASTC 4x4 void-extent constant-color blocks (0xFC 0xFD ... + RGBA16 color)
        for (uint32_t y = 0; y < rows; y++) {
            uint8_t *row = lin + (size_t)y * pitch;
            uint32_t bx = (w + 3u) / 4u;
            for (uint32_t x = 0; x < bx; x++) {
                uint8_t *blk = row + (size_t)x * 16u;
                uint32_t v = xorshift32(&s);
                uint8_t ve[16] = {
                    0xFC, 0xFD, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
                    (uint8_t)(v & 0xFFu), (uint8_t)((v >> 8) & 0xFFu),
                    (uint8_t)((v >> 16) & 0xFFu), (uint8_t)((v >> 24) & 0xFFu),
                    0x80, 0x40, 0xFF, 0xFF
                };
                memcpy(blk, ve, 16);
            }
        }
    } else {
        (void)h;
        fill_prng(lin, (size_t)rows * pitch, seed);
    }
}

// ---------- 1. nvn_pkg_residency CAS & 16 KiB non-overlap invariants ----------
static void test_pkg_residency_invariants(void) {
    size_t pg = (size_t)getpagesize();
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                  width:32 height:32 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> t1 = [g_dev newTextureWithDescriptor:td];
    id<MTLTexture> t2 = [g_dev newTextureWithDescriptor:td];
    CHECK(t1 && t2, "dummy MTLTextures created for residency tests");

    uintptr_t base = 0x700000000000ull; // synthetic disjoint address range
    nvn_pkg_res_meta_t meta;
    memset(&meta, 0, sizeof meta);

    // 1a. Full 16 KiB aligned entry -> full interior punchable
    nvn_pkg_res_t *r1 = nvn_pkg_res_register(base, 4 * pg, 1, (__bridge CFTypeRef)t1, &meta, 0);
    CHECK(r1 != NULL, "r1 registers");
    CHECK(r1->punch_lo == base && r1->punch_hi == base + 4 * pg, "r1 has full aligned punch range");
    uint32_t st1 = atomic_load(&r1->state);
    CHECK(st1 == (PKG_RES_GUEST_RESIDENT | PKG_RES_GPU_RESIDENT), "r1 starts GUEST_RESIDENT | GPU_RESIDENT");

    // 1b. Sub-page entry -> no interior page -> PKG_RES_PERMANENT
    nvn_pkg_res_t *r_sub = nvn_pkg_res_register(base + 16 * pg + 4096, pg / 2, 1, (__bridge CFTypeRef)t2, &meta, 0);
    CHECK(r_sub != NULL && (atomic_load(&r_sub->state) & PKG_RES_PERMANENT) != 0,
          "sub-page entry marked PKG_RES_PERMANENT");
    nvn_pkg_res_unregister(r_sub);

    // 1c. Register overlapping entry sharing the last 16 KiB page of r1
    nvn_pkg_res_t *r2 = nvn_pkg_res_register(base + 3 * pg, 4 * pg, 1, (__bridge CFTypeRef)t2, &meta, 0);
    CHECK(r2 != NULL, "r2 registers with shared boundary page");
    // Exclusive non-overlap: overlapping entries must both become PKG_RES_PERMANENT (neither is punchable).
    CHECK((atomic_load(&r1->state) & PKG_RES_PERMANENT) && (atomic_load(&r2->state) & PKG_RES_PERMANENT),
          "overlapping entries sharing a 16 KiB page are both marked PKG_RES_PERMANENT");
    CHECK(!nvn_pkg_res_try_begin_punch(r1) && !nvn_pkg_res_try_begin_punch(r2),
          "overlapping permanent entries cannot begin guest punch");

    // 1d. CAS invariants & mutual exclusion between GUEST_PUNCHED and GPU_VOLATILE
    nvn_pkg_res_t *r3 = nvn_pkg_res_register(base + 32 * pg, 4 * pg, 1, (__bridge CFTypeRef)t1, &meta, 0);
    CHECK(r3 && !(atomic_load(&r3->state) & PKG_RES_PERMANENT), "r3 is punchable");
    CHECK(nvn_pkg_res_try_begin_punch(r3), "try_begin_punch succeeds on clean resident entry");
    CHECK(!nvn_pkg_res_try_begin_volatile(r3), "try_begin_volatile rejected while BUSY");
    nvn_pkg_res_commit_punch(r3, 4);
    st1 = atomic_load(&r3->state);
    CHECK((st1 & (PKG_RES_GUEST_PUNCHED | PKG_RES_GPU_RESIDENT)) == (PKG_RES_GUEST_PUNCHED | PKG_RES_GPU_RESIDENT),
          "commit_punch sets GUEST_PUNCHED while GPU_RESIDENT");
    CHECK(!(st1 & (PKG_RES_GUEST_RESIDENT | PKG_RES_BUSY | PKG_RES_GPU_VOLATILE)),
          "commit_punch clears GUEST_RESIDENT, BUSY, and GPU_VOLATILE");
    CHECK(!nvn_pkg_res_try_begin_volatile(r3), "anti-double-eviction: try_begin_volatile rejected while GUEST_PUNCHED");

    for (int rp = 0; rp < 3; rp++) {
        CHECK(nvn_pkg_res_try_begin_resurrect(r3), "try_begin_resurrect succeeds for intermediate punched page");
        nvn_pkg_res_commit_resurrect_page(r3);
        CHECK((atomic_load(&r3->state) & PKG_RES_GUEST_PUNCHED) != 0,
              "GUEST_PUNCHED remains until final punched page is resurrected");
    }
    CHECK(nvn_pkg_res_try_begin_resurrect(r3), "try_begin_resurrect succeeds on final punched page");
    CHECK(!nvn_pkg_res_try_begin_volatile(r3), "try_begin_volatile rejected during resurrect");
    nvn_pkg_res_commit_resurrect_page(r3);
    st1 = atomic_load(&r3->state);
    CHECK((st1 & PKG_RES_GUEST_RESIDENT) && !(st1 & (PKG_RES_GUEST_PUNCHED | PKG_RES_BUSY)),
          "commit_resurrect_page restores GUEST_RESIDENT and clears GUEST_PUNCHED once all pages return");

    CHECK(nvn_pkg_res_try_begin_volatile(r3), "try_begin_volatile succeeds once resident again");
    nvn_pkg_res_commit_volatile(r3);
    CHECK(!nvn_pkg_res_try_begin_punch(r3), "anti-double-eviction: try_begin_punch rejected while GPU_VOLATILE");
    CHECK(nvn_pkg_res_try_restore_gpu(r3), "try_restore_gpu succeeds on volatile entry");
    nvn_pkg_res_commit_restore_gpu(r3, 0);
    nvn_pkg_res_mark_gpu_fresh(r3);

    nvn_pkg_res_unregister(r3);
    nvn_pkg_res_unregister(r2);
    nvn_pkg_res_unregister(r1);
    printf("  [OK] nvn_pkg_residency CAS & overlap invariants\n");
}

// ---------- 2. Raw anonymous reclaim proof (phys_footprint + mincore) ----------
static void test_raw_reclaim_phys_footprint(void) {
    size_t sz = 16u << 20;
    size_t pg = (size_t)getpagesize();
    size_t npg = sz / pg;
    uint8_t *p = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(p != MAP_FAILED, "raw 16 MiB mmap succeeded");
    if (p == MAP_FAILED) return;

    for (size_t off = 0; off < sz; off += pg) {
        p[off] = (uint8_t)((off / pg) | 1u);
        p[off + pg - 1] = 0x5Au;
    }
    size_t res_before = count_resident_pages(p, sz);
    uint64_t fp_before = get_phys_footprint();
    CHECK(res_before == npg, "all 16 MiB pages physically resident before punch");

    CHECK(dm_guest_reclaim_punch((uintptr_t)p, sz) == 0, "dm_guest_reclaim_punch succeeds");
    size_t res_after = count_resident_pages(p, sz);
    uint64_t fp_after = get_phys_footprint();
    double reclaimed_mb = (double)((int64_t)fp_before - (int64_t)fp_after) / (1024.0 * 1024.0);
    printf("  raw punch 16 MiB: resident %zu -> %zu pages, phys_footprint %.2f -> %.2f MiB (delta %.2f MiB)\n",
           res_before, res_after,
           (double)fp_before / (1024.0 * 1024.0), (double)fp_after / (1024.0 * 1024.0), reclaimed_mb);
    CHECK(res_after == 0, "mincore confirms 0 resident pages after dm_guest_reclaim_punch");
    CHECK(fp_before > fp_after + (12ull << 20), "phys_footprint drops by >= 12 MiB on 16 MiB punch");

    munmap(p, sz);
}

// Helper: create a pool + swizzled texture, upload it through pkg_get, return golden swizzled bytes
typedef struct {
    void *pool_mem;
    size_t pool_sz;
    NVNmemoryPool pool;
    NVNtexture tex;
    uint8_t *golden;
    size_t tex_sz;
    void *tex_mem;
} tex_fixture_t;

static int fixture_init(tex_fixture_t *f, int fmt, uint32_t w, uint32_t h, uint32_t levels, uint32_t tex_flags, uint32_t seed) {
    memset(f, 0, sizeof *f);
    size_t pg = (size_t)getpagesize();

    NVNtextureBuilder tb;
    P(nvnTextureBuilderSetDefaults)(&tb);
    P(nvnTextureBuilderSetDevice)(&tb, &g_nvn_dev);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
    P(nvnTextureBuilderSetFormat)(&tb, fmt);
    P(nvnTextureBuilderSetSize2D)(&tb, (int)w, (int)h);
    P(nvnTextureBuilderSetLevels)(&tb, (int)levels);
    P(nvnTextureBuilderSetFlags)(&tb, (int)tex_flags);
    size_t storage_sz = (size_t)P(nvnTextureBuilderGetStorageSize)(&tb);
    size_t aligned_sz = (storage_sz + pg - 1u) & ~(pg - 1u);
    if (!aligned_sz) aligned_sz = pg;

    // Give pool 1 guard page before & after so pool bounds are cleanly larger than interior texture
    f->pool_sz = aligned_sz + 2 * pg;
    f->pool_mem = mmap(NULL, f->pool_sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (f->pool_mem == MAP_FAILED) return -1;
    memset(f->pool_mem, 0, f->pool_sz);

    NVNmemoryPoolBuilder pb;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, f->pool_mem, f->pool_sz);
    if (!P(nvnMemoryPoolInitialize)(&f->pool, &pb)) return -1;

    P(nvnTextureBuilderSetStorage)(&tb, &f->pool, (ptrdiff_t)pg);
    if (!P(nvnTextureInitialize)(&f->tex, &tb)) return -1;

    const tex_t *tx = (const tex_t *)&f->tex;
    f->tex_mem = tx->mem;
    f->tex_sz = (size_t)tx->L.size;
    f->golden = calloc(1, f->tex_sz);
    if (!f->golden) return -1;

    if (tex_flags & NVN_TEXTURE_FLAGS_LINEAR) {
        fill_prng((uint8_t *)f->tex_mem, f->tex_sz, seed);
    } else {
        for (unsigned lvl = 0; lvl < (levels ? levels : 1u); lvl++) {
            uint32_t row_bytes = 0, rows = 0, slices = 0, bpb = 0;
            uint64_t base = 0;
            unsigned th = 0, td = 0;
            if (nvn_deswizzle_geom(&tx->d, lvl, 0, &row_bytes, &rows, &slices, &base, &th, &td, &bpb) == 0) {
                uint32_t lw = (w >> lvl) ? (w >> lvl) : 1u;
                uint32_t lh = (h >> lvl) ? (h >> lvl) : 1u;
                size_t lin_sz = (size_t)slices * rows * row_bytes;
                uint8_t *lin = calloc(1, lin_sz ? lin_sz : 16);
                fill_format_linear(fmt, lin, (size_t)rows * row_bytes, rows, row_bytes, lw, lh, seed + lvl * 131u);
                nvn_swizzle(&tx->d, lvl, 0, lin, row_bytes, (uint8_t *)f->tex_mem);
                free(lin);
            }
        }
    }
    memcpy(f->golden, f->tex_mem, f->tex_sz);
    P(nvnMemoryPoolFlushMappedRange)(&f->pool, (ptrdiff_t)pg, f->tex_sz);

    // Upload via tex_mtl inside a submit-thread submission so pkg_get runs -> GPU upload -> nvn_dirty_protect -> pkg_res_attach -> enqueue
    mtl_sub_begin();
    id<MTLTexture> mt = tex_mtl(tx);
    mtl_wait(mtl_sub_commit(), 5000000000ull);
    up_wait_zero(&g_up_pending, WS_READTEX);
    if (!mt) return -1;
    return 0;
}

static void fixture_destroy(tex_fixture_t *f) {
    P(nvnTextureFinalize)(&f->tex);
    P(nvnMemoryPoolFinalize)(&f->pool);
    free(f->golden);
    if (f->pool_mem && f->pool_mem != MAP_FAILED) munmap(f->pool_mem, f->pool_sz);
}

// ---------- 3. Bit-exact nvn_swizzle roundtrip & negative controls ----------
static void test_format_roundtrips_and_guards(void) {
    size_t pg = (size_t)getpagesize();
    struct {
        const char *name;
        int fmt;
        uint32_t w, h, levels;
        uint32_t seed;
    } cases[] = {
        { "RGBA8 512x512",    NVN_FORMAT_RGBA8,          512, 512, 3, 0x11111111u },
        { "R32F 512x512",     NVN_FORMAT_R32F,           512, 512, 2, 0x22222222u },
        { "BC1 512x512",      NVN_FORMAT_RGBA_DXT1,      512, 512, 2, 0x33333333u },
        { "BC7 512x512",      NVN_FORMAT_BPTC_UNORM,     512, 512, 2, 0x44444444u },
        { "ASTC4x4 512x512",  NVN_FORMAT_RGBA_ASTC_4x4,  512, 512, 2, 0x55555555u },
    };

    // Compressed BC7 with NVN_TEXTURE_FLAGS_IMAGE MUST still punch cleanly (shaders cannot write block-compressed)
    {
        tex_fixture_t fc;
        CHECK(fixture_init(&fc, NVN_FORMAT_BPTC_UNORM, 512, 512, 1, NVN_TEXTURE_FLAGS_IMAGE, 0x66666666u) == 0,
              "BC7 + IMAGE fixture initializes");
        nvn_mtl_punch_drain();
        uintptr_t plo = ((uintptr_t)fc.tex_mem + pg - 1u) & ~(pg - 1u);
        uintptr_t phi = ((uintptr_t)fc.tex_mem + fc.tex_sz) & ~(pg - 1u);
        CHECK(phi > plo && count_resident_pages((const void *)plo, phi - plo) == 0,
              "compressed BC7 + NVN_TEXTURE_FLAGS_IMAGE punches cleanly");
        CHECK(memcmp((const void *)plo, fc.golden + (plo - (uintptr_t)fc.tex_mem), phi - plo) == 0,
              "compressed BC7 + NVN_TEXTURE_FLAGS_IMAGE resurrects bit-exact");
        fixture_destroy(&fc);
    }

    for (size_t ci = 0; ci < sizeof(cases) / sizeof(cases[0]); ci++) {
        tex_fixture_t f;
        CHECK(fixture_init(&f, cases[ci].fmt, cases[ci].w, cases[ci].h, cases[ci].levels, 0, cases[ci].seed) == 0,
              cases[ci].name);
        nvn_mtl_punch_drain();

        uintptr_t plo = ((uintptr_t)f.tex_mem + pg - 1u) & ~(pg - 1u);
        uintptr_t phi = ((uintptr_t)f.tex_mem + f.tex_sz) & ~(pg - 1u);
        size_t plen = phi - plo;
        CHECK(plen >= pg, "format fixture has >= 1 interior page");

        size_t res_punched = count_resident_pages((const void *)plo, plen);
        nvn_pkg_res_t *pr = nvn_pkg_res_find_and_retain(plo);
        CHECK(pr != NULL && (atomic_load(&pr->state) & PKG_RES_GUEST_PUNCHED) != 0,
              "format texture transitions to PKG_RES_GUEST_PUNCHED");
        if (pr) nvn_pkg_res_release(pr);
        CHECK(res_punched == 0, "mincore shows 0 resident interior pages after punch");

        // Trigger fault-driven resurrection across the entire interior range and compare bit-for-bit
        CHECK(memcmp((const void *)plo, f.golden + (plo - (uintptr_t)f.tex_mem), plen) == 0,
              "fault-resurrected bytes match golden guest bytes bit-for-bit");
        size_t res_after = count_resident_pages((const void *)plo, plen);
        CHECK(res_after == plen / pg, "all faulted pages became resident again");

        printf("  [OK] bit-exact roundtrip %s (%zu KiB interior)\n", cases[ci].name, plen >> 10);
        fixture_destroy(&f);
    }

    // Negative controls: non-lossless / non-punchable formats MUST stay PKG_RES_PERMANENT and never punch
    struct {
        const char *name;
        int fmt;
        uint32_t flags;
    } neg[] = {
        { "RGB565 (rb_swap)", NVN_FORMAT_RGB565, 0 },
        { "DEPTH32F",         NVN_FORMAT_DEPTH32F, 0 },
        { "LINEAR RGBA8",     NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_LINEAR },
        { "SPARSE RGBA8",     NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_SPARSE },
    };
    for (size_t ni = 0; ni < sizeof(neg) / sizeof(neg[0]); ni++) {
        tex_fixture_t f;
        if (fixture_init(&f, neg[ni].fmt, 256, 256, 1, neg[ni].flags, 0x77770000u + (uint32_t)ni) == 0) {
            nvn_mtl_punch_drain();
            uintptr_t plo = ((uintptr_t)f.tex_mem + pg - 1u) & ~(pg - 1u);
            uintptr_t phi = ((uintptr_t)f.tex_mem + f.tex_sz) & ~(pg - 1u);
            if (phi > plo) {
                size_t res = count_resident_pages((const void *)plo, phi - plo);
                nvn_pkg_res_t *pr = nvn_pkg_res_find_and_retain(plo);
                int punched = pr && (atomic_load(&pr->state) & PKG_RES_GUEST_PUNCHED);
                int perm = !pr || (atomic_load(&pr->state) & PKG_RES_PERMANENT);
                if (pr) nvn_pkg_res_release(pr);
                CHECK(!punched && perm && res == (phi - plo) / pg, neg[ni].name);
            }
            fixture_destroy(&f);
        }
    }
    printf("  [OK] non-lossless/linear/sparse negative controls kept PKG_RES_PERMANENT\n");
}

// ---------- 4. Partial CPU write fault + multi-thread concurrency + syscall EFAULT guard ----------
typedef struct {
    volatile uint8_t *base;
    const uint8_t *golden;
    size_t npages;
    size_t pg;
    int tid;
    int is_writer;
    _Atomic int *start;
    _Atomic int *bad;
} fault_worker_t;

static void *fault_worker_fn(void *arg) {
    crash_thread_init();
    fault_worker_t *w = arg;
    while (!atomic_load_explicit(w->start, memory_order_acquire)) {}
    for (size_t p = 0; p < w->npages; p++) {
        size_t idx = (p * 7u + (size_t)w->tid * 3u) % w->npages;
        volatile uint8_t *page = w->base + idx * w->pg;
        if (w->is_writer) {
            // Write only at offset 512 + tid*16; all other bytes must survive intact
            size_t woff = 512u + (size_t)w->tid * 16u;
            uint32_t tag = 0xCAFE0000u | (uint32_t)(w->tid << 8) | (uint32_t)idx;
            volatile uint32_t *dst = (volatile uint32_t *)(page + woff);
            *dst = tag;
            if (*dst != tag) atomic_fetch_add(w->bad, 1);
        } else {
            // Read untouched regions [0..512) and [1024..pg)
            const uint8_t *g = w->golden + idx * w->pg;
            for (size_t k = 0; k < 512u; k += 64u) {
                if (page[k] != g[k]) { atomic_fetch_add(w->bad, 1); break; }
            }
            if (page[1024u] != g[1024u] || page[w->pg - 1u] != g[w->pg - 1u]) {
                atomic_fetch_add(w->bad, 1);
            }
        }
    }
    return NULL;
}

static void test_nvpkg_batch_phys_footprint(void) {
    // 4 x 4 MiB (1024x1024 RGBA8) uploaded in one batch -> verify NvPkg punch drops >= 12 MiB phys_footprint & 1024 -> 0 mincore.
    // Exact-size pools (no extra guard pages sharing the same < 128 MiB VM object) keep the pages accounted in phys_footprint across
    // up_big_src's PROT_READ newBufferWithBytesNoCopy residency commit so phys_footprint measures the full reclaim delta at punch time.
    size_t pg = (size_t)getpagesize();
    tex_fixture_t f[4];
    memset(f, 0, sizeof f);
    size_t total_pages = 0;
    @autoreleasepool {
        for (int i = 0; i < 4; i++) {
            NVNtextureBuilder tb;
            P(nvnTextureBuilderSetDefaults)(&tb);
            P(nvnTextureBuilderSetDevice)(&tb, &g_nvn_dev);
            P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
            P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
            P(nvnTextureBuilderSetSize2D)(&tb, 1024, 1024);
            P(nvnTextureBuilderSetLevels)(&tb, 1);
            size_t storage_sz = (size_t)P(nvnTextureBuilderGetStorageSize)(&tb);
            size_t aligned_sz = (storage_sz + pg - 1u) & ~(pg - 1u);
            f[i].pool_sz = aligned_sz;
            f[i].pool_mem = mmap(NULL, f[i].pool_sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
            memset(f[i].pool_mem, 0, f[i].pool_sz);
            NVNmemoryPoolBuilder pb;
            P(nvnMemoryPoolBuilderSetDefaults)(&pb);
            P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
            P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
            P(nvnMemoryPoolBuilderSetStorage)(&pb, f[i].pool_mem, f[i].pool_sz);
            CHECK(P(nvnMemoryPoolInitialize)(&f[i].pool, &pb), "batch pool initializes");
            P(nvnTextureBuilderSetStorage)(&tb, &f[i].pool, 0);
            CHECK(P(nvnTextureInitialize)(&f[i].tex, &tb), "batch tex initializes");
            const tex_t *tx = (const tex_t *)&f[i].tex;
            f[i].tex_mem = tx->mem;
            f[i].tex_sz = (size_t)tx->L.size;
            uint32_t row_bytes = 0, rows = 0, slices = 0, bpb = 0; uint64_t base = 0; unsigned th = 0, td = 0;
            nvn_deswizzle_geom(&tx->d, 0, 0, &row_bytes, &rows, &slices, &base, &th, &td, &bpb);
            uint8_t *lin = calloc(1, (size_t)rows * row_bytes);
            fill_format_linear(NVN_FORMAT_RGBA8, lin, (size_t)rows * row_bytes, rows, row_bytes, 1024, 1024, 0xCA000000u + (uint32_t)i);
            nvn_swizzle(&tx->d, 0, 0, lin, row_bytes, (uint8_t *)f[i].tex_mem);
            free(lin);
            P(nvnMemoryPoolFlushMappedRange)(&f[i].pool, 0, f[i].tex_sz);
        }
        mtl_sub_begin();
        for (int i = 0; i < 4; i++) {
            id<MTLTexture> mt = tex_mtl((const tex_t *)&f[i].tex);
            CHECK(mt != nil, "batch tex_mtl uploads");
        }
        mtl_wait(mtl_sub_commit(), 5000000000ull);
        up_wait_zero(&g_up_pending, WS_READTEX);
    }
    size_t res_before = 0;
    for (int i = 0; i < 4; i++) {
        uintptr_t plo = ((uintptr_t)f[i].tex_mem + pg - 1u) & ~(pg - 1u);
        uintptr_t phi = ((uintptr_t)f[i].tex_mem + f[i].tex_sz) & ~(pg - 1u);
        total_pages += (phi - plo) / pg;
        res_before += count_resident_pages((const void *)plo, phi - plo);
    }
    CHECK(res_before == total_pages, "all 4x4 MiB interior pages resident prior to nvn_mtl_punch_drain");
    uint64_t fp_before = get_phys_footprint();
    nvn_mtl_punch_drain();
    uint64_t fp_after = get_phys_footprint();
    size_t res_after = 0;
    for (int i = 0; i < 4; i++) {
        uintptr_t plo = ((uintptr_t)f[i].tex_mem + pg - 1u) & ~(pg - 1u);
        uintptr_t phi = ((uintptr_t)f[i].tex_mem + f[i].tex_sz) & ~(pg - 1u);
        res_after += count_resident_pages((const void *)plo, phi - plo);
    }
    printf("  4x4 MiB NvPkg batch punch: %zu pages (mincore %zu -> %zu), phys_footprint %.2f -> %.2f MiB (delta %.2f MiB)\n",
           total_pages, res_before, res_after, (double)fp_before / 1048576.0, (double)fp_after / 1048576.0,
           (double)((int64_t)fp_before - (int64_t)fp_after) / 1048576.0);
    CHECK(res_after == 0, "all 4x4 MiB NvPkg interior pages unmapped/reclaimed after punch");
    CHECK(fp_before > fp_after + (12ull << 20), "phys_footprint drops by >= 12 MiB on 16 MiB NvPkg batch punch");
    for (int i = 0; i < 4; i++) fixture_destroy(&f[i]);
}

static void test_fault_write_concurrency_and_syscall(void) {
    size_t pg = (size_t)getpagesize();
    tex_fixture_t f;
    @autoreleasepool {
        CHECK(fixture_init(&f, NVN_FORMAT_RGBA8, 2048, 2048, 1, 0, 0xABCDEF01u) == 0, "16 MiB RGBA8 fixture initializes");
    }

    uintptr_t plo = ((uintptr_t)f.tex_mem + pg - 1u) & ~(pg - 1u);
    uintptr_t phi = ((uintptr_t)f.tex_mem + f.tex_sz) & ~(pg - 1u);
    size_t npages = (phi - plo) / pg;
    CHECK(count_resident_pages((const void *)plo, phi - plo) == npages, "all 16 MiB interior pages resident before punch");
    nvn_mtl_punch_drain();
    CHECK(npages >= 512, "16 MiB RGBA8 has >= 512 punched pages");
    CHECK(count_resident_pages((const void *)plo, phi - plo) == 0, "all interior pages unmapped/reclaimed after NvPkg punch");
    uint64_t live_cnt = 0, punched_bytes = 0, vol_cnt = 0;
    nvn_pkg_res_stats(&live_cnt, &punched_bytes, &vol_cnt);
    CHECK(punched_bytes >= (uint64_t)(phi - plo) && vol_cnt == 0, "nvn_pkg_res_stats reports punched bytes with 0 volatile");

    // 4a. Host syscall read guard (dm_guest_read_prepare before kernel write(2) prevents EFAULT!)
    uint8_t *p0 = (uint8_t *)plo;
    int pfd[2] = {-1, -1};
    CHECK(pipe(pfd) == 0, "pipe created for EFAULT syscall guard test");
    dm_guest_read_prepare(p0, pg);
    ssize_t wr = write(pfd[1], p0, pg);
    CHECK(wr == (ssize_t)pg, "kernel write(2) on prepared punched page succeeds without EFAULT");
    uint8_t *pipe_buf = malloc(pg);
    ssize_t rd = read(pfd[0], pipe_buf, pg);
    CHECK(rd == (ssize_t)pg && memcmp(pipe_buf, f.golden + (plo - (uintptr_t)f.tex_mem), pg) == 0,
          "pipe readback from syscall-prepared page matches golden bytes bit-for-bit");
    free(pipe_buf);
    close(pfd[0]);
    close(pfd[1]);

    // 4b. Partial CPU write fault on a FRESH punched page (must preserve surrounding bytes!)
    uint8_t *p1 = (uint8_t *)(plo + pg);
    const uint8_t *g1 = f.golden + (size_t)((uintptr_t)p1 - (uintptr_t)f.tex_mem);
    CHECK(count_resident_pages(p1, pg) == 0, "page p1 is still punched prior to write fault");
    uint64_t c0 = 0, r0 = 0, w0 = 0, ns0 = 0;
    nvn_resurrect_stats(&c0, &r0, &w0, &ns0);

    volatile uint32_t *pw = (volatile uint32_t *)(p1 + 128);
    *pw = 0xDEADBEEFu;
    CHECK(*pw == 0xDEADBEEFu, "partial CPU write fault stores sentinel");
    CHECK(memcmp(p1, g1, 128) == 0, "bytes [0..128) before partial write preserved (not zeroed!)");
    CHECK(memcmp(p1 + 132, g1 + 132, pg - 132) == 0, "bytes [132..pg) after partial write preserved (not zeroed!)");

    uint64_t c1 = 0, r1 = 0, w1 = 0, ns1 = 0;
    nvn_resurrect_stats(&c1, &r1, &w1, &ns1);
    CHECK(w1 > w0 && c1 > c0, "write fault counter incremented in nvn_resurrect_stats");

    // 4c. Concurrent multi-thread fault storm across remaining punched pages (pages 2..65)
    size_t storm_pages = 64;
    uintptr_t storm_base = plo + 2 * pg;
    const uint8_t *storm_gold = f.golden + (size_t)(storm_base - (uintptr_t)f.tex_mem);
    CHECK(count_resident_pages((const void *)storm_base, storm_pages * pg) == 0, "storm pages start punched");

    enum { NTHR = 6 };
    pthread_t th[NTHR];
    fault_worker_t args[NTHR];
    _Atomic int start = 0, bad = 0;
    for (int i = 0; i < NTHR; i++) {
        args[i] = (fault_worker_t){
            .base = (volatile uint8_t *)storm_base,
            .golden = storm_gold,
            .npages = storm_pages,
            .pg = pg,
            .tid = i,
            .is_writer = (i >= 4), // 4 readers + 2 writers
            .start = &start,
            .bad = &bad,
        };
        pthread_create(&th[i], NULL, fault_worker_fn, &args[i]);
    }
    atomic_store_explicit(&start, 1, memory_order_release);
    for (int i = 0; i < NTHR; i++) pthread_join(th[i], NULL);
    CHECK(atomic_load(&bad) == 0, "concurrent multi-thread read/write fault storm saw 0 mismatches");

    uint64_t c2 = 0, r2 = 0, w2 = 0, ns2 = 0;
    nvn_resurrect_stats(&c2, &r2, &w2, &ns2);
    printf("  [OK] fault storm stats: total=%llu reads=%llu writes=%llu avg=%.3f ms/page\n",
           c2, r2, w2, c2 ? ((double)ns2 / 1e6 / (double)c2) : 0.0);

    // A readable predecessor alone does not establish a stream. Jump away and back,
    // then follow a host-prepared range with a native load. Neither may read ahead.
    volatile uint8_t *seek = (volatile uint8_t *)(plo + 128 * pg);
    uint64_t before_seek = nvn_dirty_punched_pages();
    (void)seek[0];
    (void)seek[64 * pg];
    (void)seek[pg];
    CHECK(before_seek - nvn_dirty_punched_pages() == 3, "nonsequential loads restore no additional pages");
    dm_guest_read_prepare((const void *)(seek + 96 * pg), pg);
    (void)seek[97 * pg];
    CHECK(before_seek - nvn_dirty_punched_pages() == 5, "a host read does not prime native read-ahead");

    fixture_destroy(&f);
}

// ---------- 5. nvnMemoryPoolFinalize RW reclaim & reuse without SIGSEGV ----------
static void test_pool_finalize_rw_reclaim(void) {
    size_t pg = (size_t)getpagesize();
    size_t sz = 16u << 20;
    uint8_t *mem = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED, "16 MiB pool memory mapped RW");
    if (mem == MAP_FAILED) return;

    for (size_t off = 0; off < sz; off += pg) mem[off] = (uint8_t)((off / pg) | 0x80u);
    CHECK(count_resident_pages(mem, sz) == sz / pg, "pool pages physically resident prior to initialize");

    NVNmemoryPoolBuilder pb;
    NVNmemoryPool pool;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, sz);
    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "16 MiB pool initializes");

    // Protect pages like texture upload does, then finalize -> must release dirty tracking AND keep RW!
    nvn_dirty_protect(mem, sz);
    uint64_t fp_before = get_phys_footprint();
    P(nvnMemoryPoolFinalize)(&pool);
    uint64_t fp_after = get_phys_footprint();
    printf("  nvnMemoryPoolFinalize RW reclaim 16 MiB: phys_footprint %.2f -> %.2f MiB (delta %.2f MiB)\n",
           (double)fp_before / (1024.0 * 1024.0), (double)fp_after / (1024.0 * 1024.0),
           (double)((int64_t)fp_before - (int64_t)fp_after) / (1024.0 * 1024.0));
    CHECK(fp_before > fp_after + (8ull << 20), "nvnMemoryPoolFinalize reclaims physical footprint on free");

    // Critical safety test: pages MUST remain PROT_READ | PROT_WRITE (direct read/write must NOT SIGSEGV)
    for (size_t off = 0; off < sz; off += pg) {
        volatile uint8_t rd_v = mem[off];
        (void)rd_v;
        mem[off] = 0x3Cu;
    }
    CHECK(mem[0] == 0x3Cu && mem[sz - pg] == 0x3Cu, "all finalized pool pages stay PROT_READ | PROT_WRITE without SIGSEGV");

    // Immediate pool address reuse must also work cleanly
    NVNmemoryPool pool2;
    CHECK(P(nvnMemoryPoolInitialize)(&pool2, &pb), "reused memory pool initializes cleanly after RW reclaim");
    P(nvnMemoryPoolFinalize)(&pool2);
    munmap(mem, sz);

    // Regression: NVN_MEMORY_POOL_FLAGS_SHADER_CODE pools (0x64 / CPU_UNCACHED|GPU_CACHED|SHADER_CODE) MUST NOT be reclaimed on Finalize
    // so lazy prog_key shader-map hashing still reads intact shader bytes.
    size_t ssz = 4u << 20;
    uint8_t *smem = mmap(NULL, ssz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(smem != MAP_FAILED, "4 MiB shader-code pool mapped RW");
    if (smem != MAP_FAILED) {
        uint8_t *sgold = malloc(ssz);
        fill_prng(smem, ssz, 0x54AD3E01u);
        memcpy(sgold, smem, ssz);
        NVNmemoryPoolBuilder spb; NVNmemoryPool spool;
        P(nvnMemoryPoolBuilderSetDefaults)(&spb);
        P(nvnMemoryPoolBuilderSetDevice)(&spb, &g_nvn_dev);
        P(nvnMemoryPoolBuilderSetFlags)(&spb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_SHADER_CODE);
        P(nvnMemoryPoolBuilderSetStorage)(&spb, smem, ssz);
        CHECK(P(nvnMemoryPoolInitialize)(&spool, &spb), "shader-code pool initializes");
        uint64_t sfp_before = get_phys_footprint();
        P(nvnMemoryPoolFinalize)(&spool);
        uint64_t sfp_after = get_phys_footprint();
        CHECK(sfp_after + (1ull << 20) >= sfp_before, "SHADER_CODE pool Finalize skips RW reclaim");
        CHECK(count_resident_pages(smem, ssz) == ssz / pg && memcmp(smem, sgold, ssz) == 0,
              "SHADER_CODE pool bytes remain intact and resident after Finalize");
        free(sgold);
        munmap(smem, ssz);
    }
    printf("  [OK] nvnMemoryPoolFinalize RW reclaim, SHADER_CODE guard, & reuse\n");
}

// Regression: finalizing a pool while an external ref / deferred-release still keeps NvPkg alive
// must immediately detach pkg_res from the residency table so a new texture allocated at the recycled VA
// is NOT falsely marked PKG_RES_PERMANENT and still punches cleanly.
static void test_pkg_res_detach_on_finalize(void) {
    size_t pg = (size_t)getpagesize();
    size_t sz = 1u << 20;
    uint8_t *mem = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(mem != MAP_FAILED, "1 MiB VA-reuse pool mapped");
    if (mem == MAP_FAILED) return;

    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                  width:256 height:256 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> t1 = [g_dev newTextureWithDescriptor:td];
    id<MTLTexture> t2 = [g_dev newTextureWithDescriptor:td];
    nvn_texdesc d = {0}; d.target = NVN_TEXTURE_TARGET_2D; d.format = NVN_FORMAT_RGBA8; d.width = 256; d.height = 256; d.levels = 1;
    nvn_texlayout L = {0}; L.size = 256u * 256u * 4u;
    nvn_pkg_res_meta_t meta = { .d = d, .L = L };

    NVNmemoryPoolBuilder pb; NVNmemoryPool pool;
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_nvn_dev);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, mem, sz);
    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "pool 1 initializes for detach test");

    uintptr_t tex_addr = (uintptr_t)mem + pg;
    nvn_pkg_res_t *old_res = nvn_pkg_res_register(tex_addr, (size_t)L.size, 1, (__bridge CFTypeRef)t1, &meta, 0);
    CHECK(old_res != NULL && !(atomic_load(&old_res->state) & PKG_RES_PERMANENT),
          "old_res registers punchable before pool finalize");

    // Simulate deferred-release still holding NvPkg while the game finalizes the pool and reuses its VA.
    P(nvnMemoryPoolFinalize)(&pool);
    CHECK(nvn_pkg_res_find_and_retain(tex_addr + pg) == NULL,
          "nvnMemoryPoolFinalize detaches pkg_res from residency lookup table immediately");

    CHECK(P(nvnMemoryPoolInitialize)(&pool, &pb), "pool 2 initializes at recycled VA");
    nvn_pkg_res_t *new_res = nvn_pkg_res_register(tex_addr, (size_t)L.size, 2, (__bridge CFTypeRef)t2, &meta, 0);
    CHECK(new_res != NULL && !(atomic_load(&new_res->state) & PKG_RES_PERMANENT),
          "new_res at recycled VA is NOT falsely marked PKG_RES_PERMANENT");
    bool can_punch = nvn_pkg_res_try_begin_punch(new_res);
    CHECK(can_punch, "new_res at recycled VA can begin guest punch");
    if (can_punch) nvn_pkg_res_abort_punch(new_res);

    // Delayed NvPkg dealloc calling nvn_pkg_res_unregister on already-detached old_res must be safe.
    nvn_pkg_res_unregister(old_res);
    nvn_pkg_res_unregister(new_res);
    P(nvnMemoryPoolFinalize)(&pool);
    munmap(mem, sz);
    printf("  [OK] nvnMemoryPoolFinalize detaches stale pkg_res before VA reuse\n");
}

// Native loads have no length hint. Only a forward stream through the same cached
// upload may restore more than one page, with no second GPU readback for speculation.
static void test_sequential_read_faults(void) {
    size_t pg = (size_t)getpagesize();
    tex_fixture_t f;
    CHECK(fixture_init(&f, NVN_FORMAT_RGBA8, 1024, 1024, 1, 0, 0x98341527u) == 0,
          "sequential fault fixture initializes");
    nvn_mtl_punch_drain();
    volatile uint8_t *src = f.tex_mem;
    size_t pages = f.tex_sz / pg;
    uint64_t stamp = nvn_dirty_now(), calls = nvn_resurrect_calls(), reads, after;
    nvn_resurrect_stats(NULL, &reads, NULL, NULL);
    CHECK(src[0] == f.golden[0] && count_resident_pages(f.tex_mem, f.tex_sz) == 1,
          "isolated first load restores exactly one page");
    CHECK(src[pg] == f.golden[pg] && count_resident_pages(f.tex_mem, f.tex_sz) == NVN_DIRTY_READ_WINDOW,
          "second consecutive load restores one bounded window");
    int exact = 1;
    for (size_t p = 2; p < pages; p++) {
        if (src[p * pg] != f.golden[p * pg]) exact = 0;
    }
    nvn_resurrect_stats(NULL, &after, NULL, NULL);
    calls = nvn_resurrect_calls() - calls;
    CHECK(exact && memcmp(f.tex_mem, f.golden, f.tex_sz) == 0, "native stream is bit-exact across every window");
    CHECK(after - reads == pages && calls == 1 + (pages + NVN_DIRTY_READ_WINDOW - 1) / NVN_DIRTY_READ_WINDOW,
          "worker requests count windows separately from restored pages");
    CHECK(!nvn_dirty_since(f.tex_mem, f.tex_sz, stamp), "read-ahead does not dirty the stream");
    src[3 * pg + 1] = 0xA7;
    CHECK(nvn_dirty_since((uint8_t *)f.tex_mem + 3 * pg, pg, stamp) &&
          !nvn_dirty_since((uint8_t *)f.tex_mem + 4 * pg, pg, stamp),
          "a prefetched page still faults and stamps only the written page");
    printf("  [OK] native sequential read: %zu pages in %llu worker requests\n", pages, (unsigned long long)calls);
    fixture_destroy(&f);
}

static void test_read_fault_boundaries(void) {
    size_t pg = (size_t)getpagesize();
    tex_fixture_t f;
    CHECK(fixture_init(&f, NVN_FORMAT_RGBA8, 256, 256, 2, 0, 0x12984567u) == 0,
          "two-level fault fixture initializes");
    // The guard page immediately following the first texture holds a second, independent upload.
    size_t level0 = 256u * 256u * 4u;
    NVNtextureBuilder tb;
    NVNtexture neighbor;
    P(nvnTextureBuilderSetDefaults)(&tb);
    P(nvnTextureBuilderSetDevice)(&tb, &g_nvn_dev);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
    P(nvnTextureBuilderSetSize2D)(&tb, 64, 64);
    P(nvnTextureBuilderSetLevels)(&tb, 1);
    size_t size = (size_t)P(nvnTextureBuilderGetStorageSize)(&tb);
    if (size != pg || f.tex_sz % pg || f.tex_sz / pg >= NVN_DIRTY_READ_WINDOW) {
        fixture_destroy(&f);
        return; // The adjacent single-page fixture needs 16 KiB host pages.
    }
    P(nvnTextureBuilderSetStorage)(&tb, &f.pool, (ptrdiff_t)(pg + f.tex_sz));
    CHECK(P(nvnTextureInitialize)(&neighbor, &tb), "adjacent texture initializes");
    uint8_t *next = (uint8_t *)f.tex_mem + f.tex_sz;
    memset(next, 0x5C, pg);
    P(nvnMemoryPoolFlushMappedRange)(&f.pool, (ptrdiff_t)(pg + f.tex_sz), pg);
    mtl_sub_begin();
    CHECK(tex_mtl((const tex_t *)&neighbor) != nil, "adjacent texture uploads");
    mtl_wait(mtl_sub_commit(), 5000000000ull);
    nvn_mtl_punch_drain();
    CHECK(count_resident_pages(f.tex_mem, f.tex_sz + pg) == 0, "both adjacent uploads start punched");
    volatile uint8_t *src = f.tex_mem;
    CHECK(src[0] == f.golden[0] && src[pg] == f.golden[pg] &&
          count_resident_pages(f.tex_mem, level0) == level0 / pg &&
          count_resident_pages((uint8_t *)f.tex_mem + level0, f.tex_sz - level0 + pg) == 0,
          "read-ahead stops before a mip requiring another readback");
    CHECK(src[level0] == f.golden[level0] && memcmp(f.tex_mem, f.golden, f.tex_sz) == 0 &&
          count_resident_pages(next, pg) == 0, "stream never restores the next texture in the same pool");
    CHECK(*(volatile uint8_t *)next == 0x5C, "adjacent owner restores its own bytes on demand");
    P(nvnTextureFinalize)(&neighbor);
    fixture_destroy(&f);
}

// ---------- 6. Multi-page batch prep_read + same-page concurrent read/write collision ----------
typedef struct {
    volatile uint8_t *base;
    const uint8_t *golden;
    size_t npages;
    size_t pg;
    int tid;
    int is_writer;
    _Atomic int *start;
    _Atomic int *bad;
} collide_worker_t;

static void *collide_worker_fn(void *arg) {
    crash_thread_init();
    collide_worker_t *w = arg;
    while (!atomic_load_explicit(w->start, memory_order_acquire)) {}
    for (size_t idx = 0; idx < w->npages; idx++) {
        volatile uint8_t *page = w->base + idx * w->pg;
        if (w->is_writer) {
            size_t woff = 512u + (size_t)w->tid * 16u;
            uint32_t tag = 0xBEEF0000u | (uint32_t)(w->tid << 8) | (uint32_t)idx;
            volatile uint32_t *dst = (volatile uint32_t *)(page + woff);
            *dst = tag;
            if (*dst != tag) atomic_fetch_add(w->bad, 1);
        } else {
            const uint8_t *g = w->golden + idx * w->pg;
            if (page[0] != g[0] || page[256] != g[256] || page[w->pg - 1u] != g[w->pg - 1u]) {
                atomic_fetch_add(w->bad, 1);
            }
        }
    }
    return NULL;
}

static void test_batch_prep_read_and_same_page_race(void) {
    size_t pg = (size_t)getpagesize();
    tex_fixture_t f;
    @autoreleasepool {
        CHECK(fixture_init(&f, NVN_FORMAT_RGBA8, 1024, 1024, 1, 0, 0x13572468u) == 0,
              "4 MiB RGBA8 fixture initializes for batch prep_read test");
    }
    uintptr_t plo = ((uintptr_t)f.tex_mem + pg - 1u) & ~(pg - 1u);
    uintptr_t phi = ((uintptr_t)f.tex_mem + f.tex_sz) & ~(pg - 1u);
    size_t npages = (phi - plo) / pg;
    nvn_mtl_punch_drain();
    CHECK(npages >= 128 && count_resident_pages((const void *)plo, phi - plo) == 0,
          "batch prep_read fixture starts fully punched");

    // 6a. Same-page head-on collision: 4 readers + 2 writers hit pages [0..31] in lockstep order.
    size_t race_pages = 32;
    enum { NTHR = 6 };
    pthread_t th[NTHR];
    collide_worker_t args[NTHR];
    _Atomic int start = 0, bad = 0;
    for (int i = 0; i < NTHR; i++) {
        args[i] = (collide_worker_t){
            .base = (volatile uint8_t *)plo,
            .golden = f.golden + (size_t)(plo - (uintptr_t)f.tex_mem),
            .npages = race_pages,
            .pg = pg,
            .tid = i,
            .is_writer = (i >= 4),
            .start = &start,
            .bad = &bad,
        };
        pthread_create(&th[i], NULL, collide_worker_fn, &args[i]);
    }
    atomic_store_explicit(&start, 1, memory_order_release);
    for (int i = 0; i < NTHR; i++) pthread_join(th[i], NULL);
    CHECK(atomic_load(&bad) == 0, "same-page lockstep reader/writer race saw 0 crashes and 0 mismatches");

    // 6b. Multi-page batch dm_guest_read_prepare on pages [32..95] leaves [96..npages) punched.
    size_t batch1 = 64;
    uintptr_t b1 = plo + race_pages * pg;
    CHECK(count_resident_pages((const void *)b1, batch1 * pg) == 0, "batch1 pages start punched");
    uint64_t c0 = 0, r0 = 0, w0 = 0, ns0 = 0;
    nvn_resurrect_stats(&c0, &r0, &w0, &ns0);
    dm_guest_read_prepare((const void *)b1, batch1 * pg);
    uint64_t c1 = 0, r1 = 0, w1 = 0, ns1 = 0;
    nvn_resurrect_stats(&c1, &r1, &w1, &ns1);
    CHECK(count_resident_pages((const void *)b1, batch1 * pg) == batch1,
          "dm_guest_read_prepare batch1 resurrects all 64 pages");
    CHECK(memcmp((const void *)b1, f.golden + (size_t)(b1 - (uintptr_t)f.tex_mem), batch1 * pg) == 0,
          "dm_guest_read_prepare batch1 bytes match golden bit-for-bit");
    size_t rem_pages = npages - race_pages - batch1;
    uintptr_t b2 = b1 + batch1 * pg;
    CHECK(count_resident_pages((const void *)b2, rem_pages * pg) == 0,
          "pages beyond batch1 remain punched (lazy residency preserved)");

    // 6c. Prepare remaining pages -> punched_bytes drops to 0 (swz_cache auto-evicts immediately).
    dm_guest_read_prepare((const void *)b2, rem_pages * pg);
    uint64_t c2 = 0, r2 = 0, w2 = 0, ns2 = 0;
    nvn_resurrect_stats(&c2, &r2, &w2, &ns2);
    CHECK(count_resident_pages((const void *)b2, rem_pages * pg) == rem_pages,
          "dm_guest_read_prepare batch2 resurrects all remaining pages");
    CHECK(memcmp((const void *)b2, f.golden + (size_t)(b2 - (uintptr_t)f.tex_mem), rem_pages * pg) == 0,
          "dm_guest_read_prepare batch2 bytes match golden bit-for-bit");
    uint64_t live_cnt = 0, punched_bytes = 0, vol_cnt = 0;
    nvn_pkg_res_stats(&live_cnt, &punched_bytes, &vol_cnt);
    CHECK(punched_bytes == 0, "punched_bytes returns to 0 after full texture batch resurrection");
    printf("  [OK] batch prep_read: %zu pages in %.3f ms (%.4f ms/page), lockstep race 0 mismatches\n",
           batch1 + rem_pages, (double)(ns2 - ns0) / 1e6,
           (double)(ns2 - ns0) / 1e6 / (double)(batch1 + rem_pages));

    fixture_destroy(&f);
}

int main(void) { @autoreleasepool {
    setenv("DM_NVN_GUEST_PUNCH", "1", 1);
    setenv("DM_NVN_POOL_FINALIZE_FREE", "1", 1);
    crash_install();
    mtl_init();
    gpa = (PFNNVNDEVICEGETPROCADDRESSPROC)h_nvnBootstrapLoader("nvnDeviceGetProcAddress");
    CHECK(gpa != NULL, "nvnBootstrapLoader resolves nvnDeviceGetProcAddress");
    NVNdeviceBuilder db;
    P(nvnDeviceBuilderSetDefaults)(&db);
    CHECK(P(nvnDeviceInitialize)(&g_nvn_dev, &db), "NVN device initializes");

    test_pkg_residency_invariants();
    test_raw_reclaim_phys_footprint();
    test_format_roundtrips_and_guards();
    test_nvpkg_batch_phys_footprint();
    test_fault_write_concurrency_and_syscall();
    test_pool_finalize_rw_reclaim();
    test_pkg_res_detach_on_finalize();
    test_sequential_read_faults();
    test_read_fault_boundaries();
    test_batch_prep_read_and_same_page_race();

    P(nvnDeviceFinalize)(&g_nvn_dev);
    mtl_drain();
    printf("t_pkg_punch: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
