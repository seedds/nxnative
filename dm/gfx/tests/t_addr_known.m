// mtl_addr_known answers whether a range lies in one memory pool as mtl_addr finds it, with no side effect: hle_nvn.c keys_hash asks it whether a shader's code is mapped, and
// through mtl_addr every pool holding shader code went into the residency set though the GPU never reads it (docs/reference/memory.md). A large pool (BIG_MIN or more)
// is answered from its range: its lookup would make a chunk buffer over the range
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
static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static int pool_resident(uint64_t a) { os_unfair_lock_lock(&g_mu); int i = pool_find(a, 1), r = i >= 0 && g_pools[i].res; os_unfair_lock_unlock(&g_mu); return r; }
int main(void) { @autoreleasepool {
    mtl_init();
    const size_t n = 4u << 20;
    uint8_t *mem = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (mem == MAP_FAILED) abort();
    uint64_t base = (uint64_t)(uintptr_t)mem;
    mtl_pool_add(mem, n);
    int res0 = g_pool_res_n;
    CHECK("a range inside the pool is known", mtl_addr_known(base + 4096, 2048));
    CHECK("the pool's last bytes are known", mtl_addr_known(base + n - 16, 16));
    CHECK("a range past the pool's end is not", !mtl_addr_known(base + n - 16, 32));
    CHECK("an address outside every pool is not", !mtl_addr_known(base + n + 4096, 16));
    CHECK("asking makes no pool resident", g_pool_res_n == res0 && !pool_resident(base));
    void *mb = NULL; uint64_t mo = 0;
    CHECK("mtl_addr finds the same range", mtl_addr(base + 4096, 2048, &mb, &mo) && mo == 4096);
    CHECK("mtl_addr makes the pool resident (what keys_hash did)", g_pool_res_n == res0 + 1 && pool_resident(base));
    mtl_pool_del(mem);
    CHECK("a removed pool holds nothing", !mtl_addr_known(base + 4096, 2048));

    // A large pool: anonymous pages, untouched, so its size costs nothing
    const size_t nb = (size_t)BIG_MIN + (32u << 20);
    uint8_t *big = mmap(NULL, nb, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (big == MAP_FAILED) abort();
    uint64_t bb = (uint64_t)(uintptr_t)big;
    mtl_pool_add(big, nb);
    int np0 = g_npool, rb0 = g_pool_res_n;
    CHECK("the large pool is in chunks", big_of(bb) >= 0);
    CHECK("a range in the large pool is known", mtl_addr_known(bb + (100u << 20), 4096));
    CHECK("the large pool's last bytes are known", mtl_addr_known(bb + nb - 16, 16));
    CHECK("a range past the large pool's end is not", !mtl_addr_known(bb + nb - 16, 32));
    CHECK("asking makes no chunk and nothing resident", g_npool == np0 && g_pool_res_n == rb0);
    CHECK("mtl_addr makes a chunk for the same range", mtl_addr(bb + (100u << 20), 4096, &mb, &mo) && g_npool == np0 + 1);
    mtl_pool_del(big);

    // The raw pool table (gmem_map) and shader-code pools: nvnMemoryPoolGetBufferAddress admits non-virtual SHADER_CODE pools (UE4 sub-allocates
    // GPU buffers from 0x64 / 0xe2 pools without nvnBufferInitialize); once nvnProgramSetShaders -> mtl_pool_shcode marks a pool as holding shader code
    // with no GPU data use, gmem_map skips it (and reclaims any buffer it already materialized), keeping dedicated shader-code pools non-resident.
    // A buffer made in it (nvnBufferInitialize) wakes and re-admits it.
    PFNNVNDEVICEGETPROCADDRESSPROC get = (PFNNVNDEVICEGETPROCADDRESSPROC)h_nvnBootstrapLoader("nvnDeviceGetProcAddress");
    PFNNVNMEMORYPOOLBUILDERSETDEFAULTSPROC pb_def = (PFNNVNMEMORYPOOLBUILDERSETDEFAULTSPROC)get(NULL, "nvnMemoryPoolBuilderSetDefaults");
    PFNNVNMEMORYPOOLBUILDERSETSTORAGEPROC pb_sto = (PFNNVNMEMORYPOOLBUILDERSETSTORAGEPROC)get(NULL, "nvnMemoryPoolBuilderSetStorage");
    PFNNVNMEMORYPOOLBUILDERSETFLAGSPROC pb_flg = (PFNNVNMEMORYPOOLBUILDERSETFLAGSPROC)get(NULL, "nvnMemoryPoolBuilderSetFlags");
    PFNNVNMEMORYPOOLINITIALIZEPROC pool_init = (PFNNVNMEMORYPOOLINITIALIZEPROC)get(NULL, "nvnMemoryPoolInitialize");
    PFNNVNMEMORYPOOLFINALIZEPROC pool_fin = (PFNNVNMEMORYPOOLFINALIZEPROC)get(NULL, "nvnMemoryPoolFinalize");
    PFNNVNMEMORYPOOLGETBUFFERADDRESSPROC pool_addr = (PFNNVNMEMORYPOOLGETBUFFERADDRESSPROC)get(NULL, "nvnMemoryPoolGetBufferAddress");
    PFNNVNBUFFERBUILDERSETDEFAULTSPROC bb_def = (PFNNVNBUFFERBUILDERSETDEFAULTSPROC)get(NULL, "nvnBufferBuilderSetDefaults");
    PFNNVNBUFFERBUILDERSETSTORAGEPROC bb_sto = (PFNNVNBUFFERBUILDERSETSTORAGEPROC)get(NULL, "nvnBufferBuilderSetStorage");
    PFNNVNBUFFERINITIALIZEPROC buf_init = (PFNNVNBUFFERINITIALIZEPROC)get(NULL, "nvnBufferInitialize");
    PFNNVNBUFFERFINALIZEPROC buf_fin = (PFNNVNBUFFERFINALIZEPROC)get(NULL, "nvnBufferFinalize");
    uint8_t *code = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0), *late = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0),
            *data = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0), *cached_sc = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (code == MAP_FAILED || late == MAP_FAILED || data == MAP_FAILED || cached_sc == MAP_FAILED) abort();
    uint64_t cb = (uint64_t)(uintptr_t)code, lb = (uint64_t)(uintptr_t)late, db = (uint64_t)(uintptr_t)data, csb = (uint64_t)(uintptr_t)cached_sc;
    NVNmemoryPoolBuilder pb; NVNmemoryPool cp, lp, dp, csp;
    pb_def(&pb); pb_sto(&pb, code, n);
    pb_flg(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_SHADER_CODE);
    CHECK("shader-code pool initializes", pool_init(&cp, &pb));
    pb_sto(&pb, late, n);
    pb_flg(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_SHADER_CODE);
    CHECK("late-marked shader-code pool initializes", pool_init(&lp, &pb));
    pb_sto(&pb, data, n);
    pb_flg(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    CHECK("data pool initializes", pool_init(&dp, &pb));
    pb_sto(&pb, cached_sc, n);
    pb_flg(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_SHADER_CODE);
    CHECK("CPU_CACHED shader-code buffer pool initializes", pool_init(&csp, &pb));
    CHECK("shader-code pool returns its own address", pool_addr(&cp) == cb);
    CHECK("late shader-code pool returns its own address", pool_addr(&lp) == lb);
    CHECK("data pool returns its own address", pool_addr(&dp) == db);
    CHECK("CPU_CACHED shader-code pool returns its own address", pool_addr(&csp) == csb);
    mtl_pool_shcode(cb + 4096);   // shader placed before gmem_map runs
    #define IN_TABLE(b) ({ id<MTLBuffer> t_ = gmem_map(); const uint8_t *e_ = (const uint8_t *)t_.contents; int in_ = 0; \
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES && !in_; k++) { uint64_t r_[2]; memcpy(r_, e_ + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r_); in_ = r_[0] <= (b) && (b) < r_[1]; } in_; })
    CHECK("a shader-code pool with placed shader stays out of the raw pool table", !IN_TABLE(cb + 4096));
    CHECK("so the table makes it not resident", !pool_resident(cb));
    CHECK("another pool's address puts it in the table", IN_TABLE(db + 4096));
    CHECK("and makes it resident", pool_resident(db));
    CHECK("a CPU_CACHED SHADER_CODE buffer pool with no shaders enters the table", IN_TABLE(csb + 4096));
    CHECK("and makes it resident", pool_resident(csb));
    CHECK("a SHADER_CODE pool enters the table before a shader is placed in it", IN_TABLE(lb + 4096) && pool_resident(lb));
    mtl_pool_shcode(lb + 4096);   // shader placed after gmem_map materialized it: reclaimed immediately
    CHECK("placing a shader in an unused SHADER_CODE pool reclaims it from the table", !IN_TABLE(lb + 4096));
    CHECK("and drops its residency", !pool_resident(lb));
    NVNbufferBuilder bbld; NVNbuffer cbuf;
    bb_def(&bbld); bb_sto(&bbld, &cp, 8192, 4096);
    CHECK("buffer in shader-code pool initializes", buf_init(&cbuf, &bbld));
    CHECK("a buffer in the shader-code pool puts it in the table", IN_TABLE(cb + 4096));
    CHECK("and makes it resident", pool_resident(cb));
    buf_fin(&cbuf); pool_fin(&cp); pool_fin(&lp); pool_fin(&dp); pool_fin(&csp);
    munmap(code, n); munmap(late, n); munmap(data, n); munmap(cached_sc, n);

    // Incremental g_pidx / g_pidx_maxhi maintenance: verify order and prefix maxima stay identical to pidx_sort()
    // across out-of-order inserts, equal-lo ties, and swap-removes (rm == last and rm != last).
    {
        uint8_t *slab = mmap(NULL, 64u << 20, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        if (slab == MAP_FAILED) abort();
        const struct { size_t off, sz; } specs[6] = {
            {32u << 20, 4u << 20}, {8u << 20, 12u << 20}, {8u << 20, 4u << 20},
            {48u << 20, 2u << 20}, {0, 2u << 20}, {16u << 20, 6u << 20},
        };
        int (^check_pidx)(void) = ^int(void) {
            os_unfair_lock_lock(&g_mu);
            int ok = g_pidx_ok != 0;
            int n_cur = g_npool;
            int *inc_idx = malloc((size_t)(n_cur ? n_cur : 1) * sizeof *inc_idx);
            uintptr_t *inc_mx = malloc((size_t)(n_cur ? n_cur : 1) * sizeof *inc_mx);
            if (n_cur) {
                memcpy(inc_idx, g_pidx, (size_t)n_cur * sizeof *inc_idx);
                memcpy(inc_mx, g_pidx_maxhi, (size_t)n_cur * sizeof *inc_mx);
            }
            // Verify strictly ordered by pidx_cmp and prefix maxhi matches fresh pidx_sort()
            for (int k = 0; k < n_cur && ok; k++) {
                if (inc_idx[k] < 0 || inc_idx[k] >= n_cur) ok = 0;
                if (k > 0 && pidx_less_ent(&g_pools[inc_idx[k]], &g_pools[inc_idx[k - 1]])) ok = 0;
            }
            g_pidx_ok = 0;
            pidx_sort();
            for (int k = 0; k < n_cur && ok; k++) {
                if (inc_mx[k] != g_pidx_maxhi[k]) ok = 0;
                if (g_pools[inc_idx[k]].lo != g_pools[g_pidx[k]].lo || g_pools[inc_idx[k]].hi != g_pools[g_pidx[k]].hi) ok = 0;
            }
            free(inc_idx); free(inc_mx);
            os_unfair_lock_unlock(&g_mu);
            return ok;
        };
        os_unfair_lock_lock(&g_mu); pidx_sort(); os_unfair_lock_unlock(&g_mu);
        for (int i = 0; i < 6; i++) {
            mtl_pool_add(slab + specs[i].off, specs[i].sz);
            CHECK("incremental pidx insert matches pidx_sort", check_pidx());
        }
        // Remove in mixed order: middle (rm != last), equal-lo tie, last (rm == last), remaining
        const int order[6] = {1, 4, 2, 5, 0, 3};
        for (int i = 0; i < 6; i++) {
            mtl_pool_del(slab + specs[order[i]].off);
            CHECK("incremental pidx swap-remove matches pidx_sort", check_pidx());
        }
        munmap(slab, 64u << 20);
    }

    // Sparse virtual pool bounding box: non-sparse addresses fast-reject, sparse addresses are detected, and UINT64_MAX/n=0 does not overflow
    {
        NVNmemoryPool vp1, vp2;
        pb_def(&pb); pb_sto(&pb, NULL, 16u << 20);
        pb_flg(&pb, NVN_MEMORY_POOL_FLAGS_VIRTUAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        CHECK("sparse virtual pool 1 initializes", pool_init(&vp1, &pb));
        CHECK("sparse virtual pool 2 initializes", pool_init(&vp2, &pb));
        uint64_t a1 = pool_addr(&vp1), a2 = pool_addr(&vp2);
        CHECK("sparse pool 1 address is flagged as sparse alias", nvn_sparse_alias(a1, a1 + 4096));
        CHECK("sparse pool 2 address is flagged as sparse alias", nvn_sparse_alias(a2, a2 + 4096));
        CHECK("unmapped sparse pool 1 address is not host readable", !nvn_host_readable(a1, 4096));
        CHECK("address below sparse bbox is not sparse alias", !nvn_sparse_alias(0x1000, 0x2000));
        CHECK("address below sparse bbox is host readable", nvn_host_readable(0x1000, 4096));
        CHECK("UINT64_MAX with n=0 does not overflow bbox check", nvn_host_readable(UINT64_MAX, 0));
        pool_fin(&vp1);
        CHECK("remaining sparse pool 2 still flagged after pool 1 drop", nvn_sparse_alias(a2, a2 + 4096));
        pool_fin(&vp2);
        CHECK("no sparse alias after all sparse pools drop", !nvn_sparse_alias(a2, a2 + 4096));
    }

    printf("t_addr_known: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
