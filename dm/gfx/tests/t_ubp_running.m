// A partly covered uniform shadow while an earlier submission still runs: that submission's inline updates are known to the CPU, so they do not refuse the shadow (the pass would end for it); its other GPU writes do.
// Splatoon Raiders updates 0x00..0x14 and 0x18..0x70 of its ink query block before each of about 150 queries a frame while the shader reads 0x00..0x70, and the page is updated again every frame
#include <stdint.h>
static uint64_t g_complete_after_copy;   // deterministic hook: advance g_done right after ubp_get copies memory, before um_overlay runs
#define UBP_T_AFTER_COPY() do { if (g_complete_after_copy) { g_done = g_complete_after_copy; g_complete_after_copy = 0; } } while (0)
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

enum { LEN = 0x20000 };
static uint8_t *mem;
static uint64_t running;   // the fence of the submission that stays unfinished

// What the open submission has queued goes into the running one
static void commit_as_running(void) { gw_commit(running); ubd_pf_reset(); g_nubd = 0; g_ubd_ver++; pend_reset(); memset(g_ubpc, 0, sizeof g_ubpc); }
static void update(uint64_t off, uint32_t value, uint64_t n) { uint32_t v[16]; for (int i = 0; i < 16; i++) v[i] = value; mtl_sub_update(v, (uint64_t)mem + off, n); }
static const uint32_t *made_shadow(uint64_t off, uint64_t n) {
    uint64_t g; const uint8_t *c; if (!ubp_get((uint64_t)mem + off, (uint64_t)mem + off + n, &g, &c)) return NULL;
    ubc_wait(g_ubp_ready); return (const uint32_t *)c;
}
static void words(const uint32_t *got, const uint32_t *want, int n, const char *label) {
    CHECK(got && !memcmp(got, want, 4 * (size_t)n), label);
    if (got) for (int i = 0; i < n; i++) if (got[i] != want[i]) fprintf(stderr, "  word %d: %#x, want %#x\n", i, got[i], want[i]);
}

int main(void) { @autoreleasepool {
    mtl_init();
    mem = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(mem != MAP_FAILED, "memory allocated"); if (mem == MAP_FAILED) return 1;
    mtl_pool_add(mem, LEN);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    running = g_done + 1000; g_fence = running;   // committed, as a running submission's fence is: g_done never passes g_fence, and objects deferred to g_fence + 1 (the open submission's update buffers) would be freed at once (defer_obj_at)
    memset(mem, 0x11, LEN);

    // The first case: every frame the same fields, with a hole (word 1) nothing updates
    update(0, 0xa0, 4); update(8, 0xa2, 4); commit_as_running();
    update(0, 0xb0, 4); update(8, 0xb2, 4);
    { const uint32_t want[] = {0xb0, 0x11111111, 0xb2}; words(made_shadow(0, 12), want, 3, "a hole beside fields updated by a running submission reads memory"); }
    commit_as_running();

    // A field only the running submission updated: memory does not hold it yet
    update(0x40, 0xc0, 4); commit_as_running();
    update(0x48, 0xc2, 4);
    { const uint32_t want[] = {0xc0, 0x11111111, 0xc2}; words(made_shadow(0x40, 12), want, 3, "a running submission's update shows through"); }
    commit_as_running();

    // Newest wins across running submissions and a page boundary
    update(0xff8, 0xd0, 16); commit_as_running();
    update(0xffc, 0xd1, 8); commit_as_running();
    update(0xff8, 0xd2, 4);
    { const uint32_t want[] = {0xd2, 0xd1, 0xd1, 0xd0}; words(made_shadow(0xff8, 16), want, 4, "several running updates in order, over a page boundary"); }
    commit_as_running();

    // A running copy or fill the CPU cannot see refuses, and only on its page
    pend_add((uint64_t)mem + 0x8000, 16, 3); commit_as_running();
    update(0x8010, 0xe0, 4);
    CHECK(!made_shadow(0x8000, 32), "a running fill refuses a shadow of its page");
    update(0x10000, 0xe1, 4);
    CHECK(made_shadow(0x10000, 32) != NULL, "and not of another page");
    commit_as_running();

    // Once it completes, memory holds the truth: what the CPU wrote after it is not overwritten by what was remembered
    g_done = running; running += 1000; g_fence = running;
    memset(mem, 0x22, LEN);
    update(0x48, 0xf2, 4);
    { const uint32_t want[] = {0x22222222, 0x22222222, 0xf2}; words(made_shadow(0x40, 12), want, 3, "a finished update is no longer laid over memory"); }
    CHECK(made_shadow(0x8000, 32) == NULL ? (update(0x8010, 0xf0, 4), made_shadow(0x8000, 32) != NULL) : 1, "a finished fill no longer refuses");
    commit_as_running();

    // A running update on a page that shares its table slot with another running page: refused rather than lost
    uint64_t other = 0;
    for (uint64_t off = 0x1000; off < LEN && !other; off += 0x1000) if (off != 0x18000 && um_slot(((uint64_t)mem + off) >> 12) == um_slot(((uint64_t)mem + 0x18000) >> 12)) other = off;
    if (other) { update(0x18000, 0xa5, 4); update(other, 0xa6, 4); commit_as_running();
        update(other + 8, 0xa7, 4);
        const uint32_t *got = made_shadow(other, 12);
        CHECK(!got || got[0] == 0xa6, "a slot collision refuses or shows the update"); commit_as_running(); }

    // Splatoon Raiders' third boss stage: about 1,550 queries in one submission, 7 updates of the block before each (about 11,000 writes). Past the pending list's old 8,192 entries the
    // submission counted as writing everywhere, and every partly covered shadow was refused while it ran
    for (int q = 0; q < 1550; q++) for (int k = 0; k < 7; k++) update(0x1c000 + 16 * k, (uint32_t)q, 4);
    CHECK(!g_pend_over, "a submission of 10,850 inline updates fits the pending list");
    commit_as_running();
    update(0x1c004, 0xb5, 4);
    { const uint32_t want[] = {1549, 0xb5}; words(made_shadow(0x1c000, 8), want, 2, "after it, a shadow of the block shows its last update while it runs"); }
    CHECK(made_shadow(0x10000, 32) != NULL || (update(0x10004, 0xb6, 4), made_shadow(0x10000, 32) != NULL), "and another block's shadow is not refused");
    commit_as_running();

    // The list has no fixed size: four times that (43,400 updates, past the 32,768 a fixed list would have held next) still fits, and the shadow after it shows the last update
    for (int q = 0; q < 6200; q++) for (int k = 0; k < 7; k++) update(0x1c000 + 16 * k, (uint32_t)q, 4);
    CHECK(!g_pend_over, "a submission of 43,400 inline updates fits the pending list");
    { const uint32_t want[] = {6199}; words(made_shadow(0x1c000, 4), want, 1, "and a shadow in it shows the last one"); }
    commit_as_running();

    // A shadow of 512 bytes or more that a running submission's update is laid over (um_overlay) is copied here: queued to the copy thread it was waited for at once, on
    // every such shadow (Ocarina of Time: half the replay thread's busy time in ubc_wait on one build). One without such bytes still goes to the copy thread
    if (ubc_on()) {
        update(0x1e010, 0xd5, 4); commit_as_running();
        update(0x1e020, 0xd6, 4);
        uint64_t h0 = ubc_head(); const uint32_t *got = made_shadow(0x1e000, 1024);
        CHECK(got && ubc_head() == h0, "a large shadow with a running update over it queues no copy");
        { const uint32_t want[] = {0x22222222, 0x22222222, 0x22222222, 0x22222222, 0xd5, 0x22222222, 0x22222222, 0x22222222, 0xd6}; words(got, want, 9, "and holds memory, the running update and the new one"); }
        update(0x12020, 0xd7, 4);
        h0 = ubc_head(); got = made_shadow(0x12000, 1024);
        CHECK(got && ubc_head() > h0, "a large shadow without running updates still goes to the copy thread");
        { const uint32_t want[] = {0x22222222, 0x22222222, 0x22222222, 0x22222222, 0x22222222, 0x22222222, 0x22222222, 0x22222222, 0xd7}; words(got, want, 9, "and holds memory and the new update"); }
        commit_as_running();
    }

    // Completion landing between ubp_get's memory copy and um_overlay must not drop the running update (small and large shadows)
    {
        update(0x11000, 0xe5, 4); commit_as_running();
        update(0x11008, 0xe6, 4);
        g_complete_after_copy = running;
        const uint32_t *got = made_shadow(0x11000, 12);
        CHECK(g_done == running, "small shadow completion hook fired");
        { const uint32_t want[] = {0xe5, 0x22222222, 0xe6}; words(got, want, 3, "small shadow keeps running update when fence completes after memcpy"); }
        running = g_done + 1000; g_fence = running;
        commit_as_running();

        update(0x13010, 0xe7, 4); commit_as_running();
        update(0x13020, 0xe8, 4);
        g_complete_after_copy = running;
        got = made_shadow(0x13000, 1024);
        CHECK(g_done == running, "large shadow completion hook fired");
        { const uint32_t want[] = {0x22222222, 0x22222222, 0x22222222, 0x22222222, 0xe7, 0x22222222, 0x22222222, 0x22222222, 0xe8}; words(got, want, 9, "large shadow keeps running update when fence completes after memcpy"); }
        running = g_done + 1000; g_fence = running;
        commit_as_running();
    }

    // ub_padded on a >= 512-byte short binding with a partial deferred update must wait for dm-ub-copy before reading ubp_get's shadow
    if (ubc_on()) {
        ubd_pf_reset(); g_nubd = 0; g_ubd_ver++; pend_reset(); memset(g_ubpc, 0, sizeof g_ubpc);
        memset(mem + 0x10000, 0x33, 512);
        update(0x10008, 0x77777777u, 4);
        if (!g_cur_arena || g_cur_arena->used + 4096 > g_cur_arena->len) { id<MTLBuffer> tmp; arena_alloc(4096, &tmp); }
        memset(g_cur_arena->cpu + g_cur_arena->used, 0xee, 4096);   // poison upcoming arena slots so an unwaited read sees 0xee
        enum { STALL = 32 << 20 }; uint8_t *ss = malloc(STALL), *sd = malloc(STALL);
        CHECK(ss && sd, "stall buffers allocated");
        if (ss && sd) {
            memset(ss, 0x5a, STALL);
            ubc_push(sd, ss, STALL);   // keep dm-ub-copy busy behind this large copy
            NvShader *sh = [NvShader new]; snprintf(sh->key, sizeof sh->key, "ub_padded_test");
            p_bind_buf u = {.stage = 2, .index = 0, .addr = (uint64_t)mem + 0x10000, .size = 512};
            id<MTLBuffer> pb = nil;
            uint64_t gpu = ub_padded(sh, 2, 0, &u, 512, 1024, mem + 0x10000, &pb);
            CHECK(pb && gpu >= pb.gpuAddress && gpu + 1024 <= pb.gpuAddress + pb.length, "ub_padded returned an arena slice");
            if (pb) {
                const uint32_t *got = (const uint32_t *)((const uint8_t *)pb.contents + (gpu - pb.gpuAddress));
                int ok_body = 1, ok_pad = 1;
                for (int i = 0; i < 128; i++) if (got[i] != (i == 2 ? 0x77777777u : 0x33333333u)) { ok_body = 0; break; }
                for (int i = 128; i < 256; i++) if (got[i] != 0) { ok_pad = 0; break; }
                CHECK(ok_body, "ub_padded waited for dm-ub-copy and copied memory plus deferred update");
                CHECK(ok_pad, "ub_padded zero-padded the tail past the binding size");
            }
            ubc_wait(ubc_head());
        }
        free(ss); free(sd);
        ubd_pf_reset(); g_nubd = 0; g_ubd_ver++; pend_reset(); memset(g_ubpc, 0, sizeof g_ubpc);
    }

    // A counter report of a running submission: the host writes its 16 bytes when the submission completes, so they refuse a shadow over them and nothing else on their page
    // (Ori and the Will of the Wisps: two timestamp reports a frame in the page of its uniform blocks, issue #1660)
    mtl_sub_counter((uint64_t)mem + 0x14000, 0); commit_as_running(); g_npost = 0;
    update(0x14104, 0xc5, 4);
    { const uint32_t want[] = {0x22222222, 0xc5}; words(made_shadow(0x14100, 8), want, 2, "a running report does not refuse a shadow beside it on its page"); }
    update(0x14014, 0xc6, 4);
    CHECK(!made_shadow(0x13ff8, 32), "a shadow over a running report's bytes is refused");
    CHECK(g_ubp_why[5] > 0, "and counted as a report still to land");
    commit_as_running();
    // A samples-passed result (OP_REPORT_COUNTER notes it as the report above) refuses the same way
    hw_note((uint64_t)mem + 0x15000); commit_as_running();
    update(0x15014, 0xc7, 4);
    CHECK(!made_shadow(0x15008, 16), "a shadow over a running samples-passed result is refused");
    update(0x15204, 0xc8, 4);
    CHECK(made_shadow(0x15200, 8) != NULL, "and one beside it on its page is not");
    commit_as_running();
    // More reports than the ring's free slots: they count by page as before, so nothing on their pages is read from memory too early
    for (int i = 0; i < HW_N + 1; i++) hw_note((uint64_t)mem + 0x16000 + 16 * (uint64_t)(i % 64));
    commit_as_running();
    update(0x16804, 0xc9, 4);
    CHECK(!made_shadow(0x16800, 8), "reports past the ring refuse their whole page");
    commit_as_running();
    // Once they have landed nothing refuses
    g_done = running; running += 1000; g_fence = running;
    update(0x14014, 0xca, 4);
    CHECK(made_shadow(0x13ff8, 32) != NULL, "a landed report no longer refuses");
    update(0x16804, 0xcb, 4);
    CHECK(made_shadow(0x16800, 8) != NULL, "nor do landed reports past the ring");
    commit_as_running();

    // um_ent 16-bit fence offsets: odd byte offsets/lengths and rebase past 65,535 fences preserving live bytes and dropping expired bytes
    {
        uint64_t a = (uint64_t)mem + 0x17000;
        uint8_t b1[7] = {0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77};
        uint8_t b2[3] = {0xaa, 0xbb, 0xcc};
        uint64_t f0 = g_done + 100;
        um_put(a + 1, a + 8, b1, f0, g_done);   // odd offset + odd length (7 bytes)
        CHECK(!um_range_live(a, a + 1, g_done) && um_range_live(a + 1, a + 2, g_done) && um_range_live(a + 7, a + 8, g_done) && !um_range_live(a + 8, a + 9, g_done),
              "um_put odd offset/length marks exact byte range");
        uint8_t out[12]; memset(out, 0x99, sizeof out);
        um_overlay(a, a + 12, out, g_done);
        CHECK(out[0] == 0x99 && memcmp(out + 1, b1, 7) == 0 && out[8] == 0x99, "um_overlay copies exact odd-length bytes");
        // Advance done past f0, write a live byte at f1 near the 65535 window edge, then write at f2 > f_base + 65535 to force rebase
        uint64_t f1 = f0 + 65400;
        uint64_t done1 = f0 + 500;   // f0 is expired, f1 is live
        um_put(a + 9, a + 12, b2, f1, done1);
        uint64_t f2 = f1 + 300;      // exceeds 65535 above original f_base -> triggers live-byte rebase
        uint8_t b3[1] = {0xee};
        um_put(a + 0, a + 1, b3, f2, done1);
        CHECK(!um_range_live(a + 1, a + 8, done1), "um_put rebase expires bytes <= done");
        CHECK(um_range_live(a + 9, a + 12, done1) && um_range_live(a + 0, a + 1, done1), "um_put rebase preserves live bytes > done");
        memset(out, 0x99, sizeof out);
        um_overlay(a, a + 12, out, done1);
        CHECK(out[0] == 0xee && out[1] == 0x99 && out[7] == 0x99 && memcmp(out + 9, b2, 3) == 0,
              "um_overlay after rebase lays live pre-rebase and post-rebase bytes accurately");
        g_done = f2; running = g_done + 1000; g_fence = running;
    }

    // ubp_get unchanged-shadow reuse: updating an unrelated UBO advances g_npend without invalidating a cached shadow
    {
        ubd_pf_reset(); g_nubd = 0; g_ubd_ver++; pend_reset(); memset(g_ubpc, 0, sizeof g_ubpc);
        update(0x19000, 0x12345678u, 4);
        uint64_t g1 = 0, g2 = 0; const uint8_t *c1 = NULL, *c2 = NULL;
        uint64_t m0 = g_ubp_made, r0 = g_ubp_reused;
        CHECK(ubp_get((uint64_t)mem + 0x19000, (uint64_t)mem + 0x19040, &g1, &c1), "initial partial shadow created");
        CHECK(g_ubp_made == m0 + 1, "initial partial shadow increments g_ubp_made");
        update(0x1a000, 0x87654321u, 4);   // unrelated UBO advances g_npend
        CHECK(ubp_get((uint64_t)mem + 0x19000, (uint64_t)mem + 0x19040, &g2, &c2), "partial shadow reused after unrelated UBO update");
        CHECK(g_ubp_made == m0 + 1 && g_ubp_reused == r0 + 1 && g2 == g1 && c2 == c1,
              "unchanged partial shadow returns identical gpu/cpu without reallocating");
        update(0x19004, 0xdeadbeefu, 4);   // overlapping update must rebuild shadow
        uint64_t g3 = 0; const uint8_t *c3 = NULL;
        CHECK(ubp_get((uint64_t)mem + 0x19000, (uint64_t)mem + 0x19040, &g3, &c3), "overlapping UBO update rebuilds shadow");
        ubc_wait(g_ubp_ready);
        CHECK(g_ubp_made == m0 + 2 && ((const uint32_t *)c3)[0] == 0x12345678u && ((const uint32_t *)c3)[1] == 0xdeadbeefu,
              "rebuilt shadow contains both old and new overlapping writes");

        // Tracking overflow can leave g_npend and g_sbw_gen unchanged: a cached shadow must still be rejected
        uint64_t g4 = 0; const uint8_t *c4 = NULL;
        g_pend_over = 1;
        CHECK(!ubp_shadow((uint64_t)mem + 0x19000, (uint64_t)mem + 0x19040, &g4, &c4), "g_pend_over rejects cached shadow even when g_npend is unchanged");
        g_pend_over = 0;
        g_sbw_over = 1;
        CHECK(!ubp_shadow((uint64_t)mem + 0x19000, (uint64_t)mem + 0x19040, &g4, &c4), "g_sbw_over rejects cached shadow even when g_sbw_gen is unchanged");
        g_sbw_over = 0;
    }

    pend_reset(); g_nubd = 0;
    printf("t_ubp_running: %d checks, %d failed\n", checks, failed); fflush(stdout);
    _exit(failed != 0);
}}
