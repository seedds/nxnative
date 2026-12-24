// The raw pool table words of the argument blocks encoded so far follow the pools at commit (nvn_mtl.m gmem_slot_note, gmem_commit_patch): a pool made after a block was encoded is in the
// table its word points at when the GPU reads it, a word behind the pools or holding an older table is rewritten and counted, a word that is current is left alone, and the commit before an
// indirect-count multi-draw's count wait (mdi_wait) patches them too and clears the list of noted words.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
// Whether the table the GPU address names has an entry that starts at the guest address (every table is the current one's or an older, still alive one)
static int table_has(uint64_t table_gpu, uint64_t guest) {
    if (!g_gmem_buf || g_gmem_buf.gpuAddress != table_gpu) return 0;
    const uint8_t *t = g_gmem_buf.contents;
    for (unsigned k = 1, n = (unsigned)(g_gmem_buf.length / DMSH_GMEM_MAP_ENTRY); k < n; k++) { uint64_t lo; memcpy(&lo, t + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof lo); if (lo == guest) return 1; }
    return 0;
}
int main(void) { @autoreleasepool {
    mtl_init();
    const uint64_t MB = 1ull << 20;
    uint8_t *mem = mmap(NULL, 64 * MB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (mem == MAP_FAILED) abort();
    uint64_t a = (uint64_t)(uintptr_t)mem;
    mtl_pool_add(mem, 4 * MB); mtl_pool_addressed(mem, 4 * MB);
    mtl_sub_begin();
    uint64_t t0 = gmem_map_gpu();                    // the table two argument blocks were encoded with
    uint64_t w0 = t0, w1 = t0, w2 = 0;
    uint64_t words0, older0, behind0; mtl_gmem_words(&words0, &older0, &behind0);
    gmem_slot_note(&w0, NULL); gmem_slot_note(&w1, NULL);
    gmem_commit_patch();
    uint64_t words, older, behind; mtl_gmem_words(&words, &older, &behind);
    CHECK("an unchanged table leaves the words alone", w0 == t0 && w1 == t0 && g_gmem_buf.gpuAddress == t0);
    CHECK("two words counted, none out of date", words - words0 == 2 && older == older0 && behind == behind0);
    // Unrelated pool churn (adding and deleting an unaddressed pool) bumps g_pool_gen without changing addressed entries:
    // gmem_map_ex must reuse the existing MTLBuffer with zero residency commit and zero word patching.
    {
        id<MTLBuffer> keep_buf = g_gmem_buf;
        uint64_t built0 = atomic_load(&g_gmem_built), reused0 = atomic_load(&g_gmem_reused);
        uint64_t gen0 = atomic_load(&g_pool_gen);
        mtl_pool_add(mem + 44 * MB, 4 * MB);   // unaddressed: bumps g_pool_gen, omitted from gmem_map
        CHECK("unaddressed pool bumps g_pool_gen", atomic_load(&g_pool_gen) != gen0);
        uint64_t w_dedup = t0;
        gmem_slot_note(&w_dedup, NULL);
        gmem_commit_patch();
        mtl_gmem_words(&words, &older, &behind);
        CHECK("unrelated pool add reuses g_gmem_buf without rebuild", g_gmem_buf == keep_buf && w_dedup == t0 && atomic_load(&g_gmem_built) == built0 && atomic_load(&g_gmem_reused) == reused0 + 1);
        CHECK("reused table leaves behind/older counts untouched", older == older0 && behind == behind0);
        mtl_pool_del(mem + 44 * MB);           // unaddressed removal also bumps g_pool_gen without changing entries
        id<MTLBuffer> after_del = gmem_map();
        CHECK("unrelated pool del also reuses g_gmem_buf without rebuild", after_del == keep_buf && atomic_load(&g_gmem_built) == built0 && atomic_load(&g_gmem_reused) == reused0 + 2);
    }
    mtl_pool_add(mem + 8 * MB, 4 * MB); mtl_pool_addressed(mem + 8 * MB, 4 * MB);              // a pool made after the blocks were encoded
    CHECK("the table the words hold lacks it", !table_has(t0, a + 8 * MB));
    gmem_slot_note(&w0, NULL); gmem_slot_note(&w1, NULL);
    gmem_commit_patch();
    uint64_t t1 = g_gmem_buf.gpuAddress;
    CHECK("a new table was built, not the old one refilled", t1 != t0);
    CHECK("both words point at it", w0 == t1 && w1 == t1);
    CHECK("it holds the pool made after they were encoded", table_has(t1, a + 8 * MB));
    mtl_gmem_words(&words, &older, &behind);
    CHECK("two words counted as behind the pools", behind - behind0 == 2 && older == older0);
    mtl_pool_add(mem + 16 * MB, 4 * MB); mtl_pool_addressed(mem + 16 * MB, 4 * MB);
    uint64_t t2 = gmem_map_gpu();                    // another block is encoded with the newer table, then the pools change again
    mtl_pool_add(mem + 24 * MB, 4 * MB); mtl_pool_addressed(mem + 24 * MB, 4 * MB);
    w2 = t1;                                         // a block encoded with the older table
    uint64_t w3 = t2;                                // and one with the table that now lags the pools
    gmem_slot_note(&w2, NULL); gmem_slot_note(&w3, NULL);
    gmem_commit_patch();
    uint64_t t3 = g_gmem_buf.gpuAddress;
    CHECK("the words follow the last table", w2 == t3 && w3 == t3 && t3 != t2);
    CHECK("it holds all four added pools", table_has(t3, a + 8 * MB) && table_has(t3, a + 16 * MB) && table_has(t3, a + 24 * MB));
    mtl_gmem_words(&words, &older, &behind);
    CHECK("one word counted as older, one as behind", older - older0 == 1 && behind - behind0 == 3);
    gmem_commit_patch();                             // nothing noted since
    CHECK("a commit with no words changes nothing", g_gmem_buf.gpuAddress == t3);
    // a write log is read against the table the shader searched: when its block's word is repointed at a newer table, the log follows it
    id<MTLBuffer> t3buf = g_gmem_buf;
    uint64_t w4 = t3; (void)gml_take(t3buf); NvGmlLog *lg = g_gml_last;
    CHECK("a log is taken with the table its block holds", lg && lg->map == t3buf);
    mtl_pool_add(mem + 32 * MB, 4 * MB); mtl_pool_addressed(mem + 32 * MB, 4 * MB);             // a pool the block's table lacks
    gmem_slot_note(&w4, (__bridge void *)lg);
    gmem_commit_patch();
    CHECK("its word follows the newer table", w4 == g_gmem_buf.gpuAddress && w4 != t3);
    CHECK("and its log is read against that table, not the older one", lg->map == g_gmem_buf && lg->map != t3buf);
    // an indirect-count multi-draw's wait commits the command buffer mid-submission (mdi_wait): the words of the blocks encoded before it follow the pools there, before the GPU reads them
    uint64_t w8 = g_gmem_buf.gpuAddress;             // a block encoded with the table as it is now
    mtl_pool_add(mem + 48 * MB, 4 * MB); mtl_pool_addressed(mem + 48 * MB, 4 * MB);             // then a pool that table lacks
    gmem_slot_note(&w8, NULL);
    mdi_wait();
    CHECK("a count wait's commit points the words encoded before it at the pools", w8 == g_gmem_buf.gpuAddress && table_has(w8, a + 48 * MB));
    CHECK("and leaves none of them noted, so the next commit does not rewrite them after the GPU ran them", g_gmem_nslots == 0);
    CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull));
    CHECK("GPU has no submission error", !mtl_last_commit_error());
    {   // A pointer in a bound storage slot reaches an existing pool that no address getter exposed.
        mtl_sub_begin();
        uint8_t *src = mem + 32 * MB, *dst = mem + 40 * MB; uint64_t ptr = (uint64_t)(uintptr_t)dst + 0x100;
        mtl_pool_add(dst, 4 * MB);
        CHECK("unaddressed target is absent", !table_has(gmem_map_gpu(), (uint64_t)(uintptr_t)dst));
        NvShader *sh = [NvShader new]; sh->rf.ngptr = 1; sh->rf.gptr[0].reg = 0; sh->rf.gptr[0].off = 8;
        S.ssbo[0][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)src, .size = 16}; memcpy(src + 8, &ptr, 8);
        uint64_t w = gmem_map_gpu(); gmem_slot_note(&w, NULL);
        gmem_discover(sh, 0); gmem_commit_patch();
        CHECK("pointer discovery patches the existing table", table_has(w, (uint64_t)(uintptr_t)dst));
        int ranges = g_naddr; ptr += 0x100; memcpy(src + 8, &ptr, 8); gmem_discover(sh, 0);
        CHECK("interior pointers reuse one logical range", g_naddr == ranges);
        uint8_t *dst2 = mem + 56 * MB; mtl_pool_add(dst2, 4 * MB); ptr = (uint64_t)(uintptr_t)dst2;
        S.ssbo[0][0].size = 15; memcpy(src + 8, &ptr, 8); gmem_discover(sh, 0);
        CHECK("a short source stays unread", !table_has(gmem_map_gpu(), ptr));
        S.ssbo[0][0].size = 16; gmem_discover(sh, 0);
        CHECK("new pointer data without rebinding is discovered", table_has(gmem_map_gpu(), ptr));
        uint8_t *small = mem + 36 * MB + 0x1000; mtl_pool_add(small, 0x1000); uint64_t inside = (uint64_t)(uintptr_t)small + 16;
        memcpy(src + 8, &inside, 8); gmem_discover(sh, 0);
        CHECK("discovery starts at the logical pool, excluding Metal's aligned padding", table_has(gmem_map_gpu(), (uint64_t)(uintptr_t)small));
        uint8_t *dst3 = mem + 60 * MB; mtl_pool_add(dst3, 4 * MB); uint64_t queued = (uint64_t)(uintptr_t)dst3;
        uint64_t invalid = UINT64_MAX; mtl_sub_update(&invalid, (uint64_t)(uintptr_t)src + 8, 8);
        CHECK("unaddressed target can prime the lookup cache", mtl_addr_known(queued, 1));
        gmem_discover(sh, 0);
        CHECK("an all-ones word cannot admit an unrelated cached pool", !table_has(gmem_map_gpu(), queued));
        mtl_sub_update(&queued, (uint64_t)(uintptr_t)src + 8, 8); gmem_discover(sh, 0);
        CHECK("a queued inline pointer update is discovered", table_has(gmem_map_gpu(), queued));
        // Encoding reuses the existing table without rebuilding mid-submission; gmem_commit_patch rebuilds once at commit and updates both slot and write log.
        id<MTLBuffer> before_enc = g_gmem_buf;
        uint8_t *dst4 = mem + 52 * MB; mtl_pool_add(dst4, 4 * MB); mtl_pool_addressed(dst4, 4 * MB);
        id<MTLBuffer> enc_map = gmem_map_for_encode();
        CHECK("gmem_map_for_encode reuses existing table without mid-encoding rebuild", enc_map == before_enc && g_gmem_buf == before_enc);
        uint64_t w_enc = enc_map.gpuAddress; (void)gml_take(enc_map); NvGmlLog *lg_enc = g_gml_last;
        gmem_slot_note(&w_enc, (__bridge void *)lg_enc);
        gmem_commit_patch();
        CHECK("gmem_commit_patch rebuilds once and patches slot + log for deferred pool", w_enc == g_gmem_buf.gpuAddress && w_enc != before_enc.gpuAddress && lg_enc->map == g_gmem_buf && table_has(w_enc, (uint64_t)(uintptr_t)dst4));
        // Source lies outside registered memory, or crosses its end: no CPU dereference.
        S.ssbo[0][0].addr = 1; gmem_discover(sh, 0);
        S.ssbo[0][0].addr = (uint64_t)(uintptr_t)src + 4 * MB - 12; gmem_discover(sh, 0);
        CHECK("invalid sources leave the table intact", table_has(gmem_map_gpu(), ptr));
        CHECK("pointer update submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull));
    }
    printf("t_gmem_words: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
