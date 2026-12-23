// The registration indexes by storage address (nvn_mtl.m: bcp_idx for compressed-alias pairs, ua_reg_idx for uncompressed aliases) and the table of each ID's place in
// them (id_pos): a registration finds its ID, or that it is absent, by that place instead of walking its address's cell. KTGL (Age of Calamity) registers a texture into the
// next ID of a ring before every bind, so a few textures gather thousands of IDs. Against a model of which address each ID is registered at, through registrations, removals
// that move a cell's last entry into the hole, an ID moving between addresses, removals of IDs that are not there and a cell emptied and made again: every cell holds each
// of its IDs once, and the table gives each ID's index. Last, a ring of 20,000 IDs cycled over a few textures, which walked thousands of entries a registration before
// (it prints the time).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

enum { NID = 6000, NMEM = 4 };
static char g_store[NMEM][64];                 // the storage addresses: keys only, never read
static int g_at[NID];                          // the model: the address an ID is registered at (index into g_store), or -1

static tex_t tex_at(int m) {
    tex_t t = {.magic = MAGIC('T','E','X',0), .mem = (uint8_t *)g_store[m]};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA32F, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1};
    return t;
}
static void reg(int id_, int m, int add) { tex_t t = tex_at(m); bcp_idx(id_, &t, add); ua_reg_idx(id_, &t, add); }
static void move_to(int id_, int m) {   // as mtl_reg_tex: out of the old address first, then into the new one
    if (g_at[id_] >= 0) reg(id_, g_at[id_], 0);
    if (m >= 0) reg(id_, m, 1);
    g_at[id_] = m;
}
// Every cell against the model: its size, each ID once and at the address the model says, and the table's index for it
static int consistent(const char *when) {
    int ok = 1;
    static uint8_t seen[NID];
    for (int m = 0; m < NMEM; m++) {
        const void *k = g_store[m];
        int want = 0; for (int i = 0; i < NID; i++) want += g_at[i] == m;
        const bcp_cell *b = nvn_hm_get(&g_bcp_idx, &k);
        const ua_reg_cell *u = nvn_hm_get(&g_ua_reg, &k);
        if ((b ? (int)b->n : 0) != want || (u ? (int)u->n : 0) != want) { fprintf(stderr, "%s: address %d holds %u / %u, the model %d\n", when, m, b ? b->n : 0, u ? u->n : 0, want); ok = 0; continue; }
        if (b && (b->nk[bcp_side(16)] != b->n || b->nk[bcp_side(8)] || b->nk[bcp_side(-8)] || b->nk[bcp_side(-16)])) { fprintf(stderr, "%s: address %d miscounts its sides\n", when, m); ok = 0; }
        memset(seen, 0, sizeof seen);
        for (uint32_t i = 0; b && i < b->n; i++) {
            int id_ = b->e[i].id;
            if (id_ < 0 || id_ >= NID || g_at[id_] != m || seen[id_]++ || id_pos_get(&g_bcp_pos, id_, k) != i) { fprintf(stderr, "%s: compressed-alias cell %d entry %u (ID %d)\n", when, m, i, id_); ok = 0; break; }
        }
        memset(seen, 0, sizeof seen);
        for (uint32_t i = 0; u && i < u->n; i++) {
            int id_ = u->e[i].id;
            if (id_ < 0 || id_ >= NID || g_at[id_] != m || seen[id_]++ || ua_reg_find(u, k, id_) != i) { fprintf(stderr, "%s: uncompressed-alias cell %d entry %u (ID %d)\n", when, m, i, id_); ok = 0; break; }
        }
    }
    return ok;
}

int main(void) { @autoreleasepool {
    for (int i = 0; i < NID; i++) g_at[i] = -1;
    uint32_t seed = 12345;
    #define RND(n) ((int)((seed = seed * 1664525u + 1013904223u) >> 8) % (n))

    // Many IDs at one address, then removals from the middle (the last entry moves into the hole)
    for (int i = 0; i < 3000; i++) move_to(i, 0);
    CHECK(consistent("3,000 IDs at one address"), "3,000 IDs registered at one address are each there once, at their index");
    for (int i = 0; i < 3000; i += 3) move_to(i, -1);
    CHECK(consistent("a third removed"), "removals from the middle of a cell keep every moved entry's index");

    // Registering an ID again where it already is changes nothing
    { tex_t t = tex_at(0); bcp_idx(1, &t, 1); ua_reg_idx(1, &t, 1); }
    CHECK(consistent("registered again"), "an ID registered again at its address stays once");

    // Removing an ID that is not there, at its address or at another one, changes nothing
    { tex_t t0 = tex_at(0), t1 = tex_at(1); bcp_idx(0, &t0, 0); ua_reg_idx(0, &t0, 0); bcp_idx(2, &t1, 0); ua_reg_idx(2, &t1, 0); }
    CHECK(consistent("absent removals"), "removing an ID that is not at that address changes nothing");

    // An ID's place at one address does not stand for another address
    CHECK(id_pos_get(&g_ua_pos, 1, g_store[1]) == ~0u && ua_reg_find(nvn_hm_get(&g_ua_reg, &(const void *){g_store[0]}), g_store[1], 1) != 0, "the table answers only for the ID's own address");

    // Random moves between the addresses and removals, as a ring of IDs cycles textures
    for (int step = 0; step < 60000; step++) {
        int id_ = RND(NID), m = RND(NMEM + 1) - 1;
        move_to(id_, m);
        if (step % 5000 == 4999 && !consistent("random moves")) { CHECK(0, "random moves keep every cell and index"); break; }
    }
    CHECK(consistent("after random moves"), "random moves keep every cell and index");

    // A cell emptied and made again
    for (int i = 0; i < NID; i++) if (g_at[i] == 2) move_to(i, -1);
    { const void *k = g_store[2]; CHECK(!nvn_hm_get(&g_bcp_idx, &k) && !nvn_hm_get(&g_ua_reg, &k), "an emptied address has no cell"); }
    move_to(7, 2); move_to(8, 2); move_to(7, -1);
    CHECK(consistent("cell made again"), "a cell made again finds its IDs");

    for (int i = 0; i < NID; i++) move_to(i, -1);
    CHECK(consistent("all removed"), "every ID removed leaves no cell");

    // Pairs are still found among many entries of one side, from either side, and only while both are there
    {
        for (int i = 0; i < 500; i++) reg(i, 0, 1);
        tex_t bc = tex_at(0); bc.serial = 1; bc.d.format = NVN_FORMAT_BPTC_UNORM; bc.d.width = bc.d.height = 256;
        tex_t other = bc; other.d.format = NVN_FORMAT_RGBA_DXT1;   // 8 bytes a block: no side of a 16-byte pair
        uint64_t g0 = g_bcp_pair_gen; bcp_idx(600, &other, 1);
        CHECK(g_bcp_pair_gen == g0 && !g_nbcp_uncomp, "a side of another block size pairs with none");
        bcp_idx(601, &bc, 1);
        CHECK(g_bcp_pair_gen == g0 + 1 && g_nbcp_uncomp == 500, "a compressed side added last pairs with every uncompressed one");
        reg(700, 0, 1);
        CHECK(g_bcp_pair_gen == g0 + 2 && g_nbcp_uncomp == 501, "an uncompressed side added last finds the compressed one");
        bcp_idx(601, &other, 1); reg(701, 0, 1);   // registered again in place, as another side
        CHECK(g_bcp_pair_gen == g0 + 2 && g_nbcp_uncomp == 501, "a side replaced in place pairs no more");
        bcp_idx(601, &other, 0); bcp_idx(600, &other, 0); reg(700, 0, 0); reg(701, 0, 0);
        for (int i = 0; i < 500; i++) reg(i, 0, 0);
        const void *k = g_store[0]; CHECK(!nvn_hm_get(&g_bcp_idx, &k) && !g_nbcp_uncomp, "the pairs' cell empties");
    }

    // KTGL's ring: 20,000 IDs, each registration moving the next ID onto one of 3 textures
    {
        enum { RING = 20000, REGS = 400000 };
        static int at[RING]; for (int i = 0; i < RING; i++) at[i] = -1;
        uint64_t t0 = bp_now();
        for (int r = 0; r < REGS; r++) {
            int id_ = 1000 + r % RING, m = r % 3;
            if (at[id_ - 1000] >= 0) reg(id_, at[id_ - 1000], 0);
            reg(id_, m, 1); at[id_ - 1000] = m;
        }
        double ms = (bp_now() - t0) / 1e6;
        printf("a ring of %d IDs over 3 textures, %d registrations: %.1f ms (%.0f ns each)\n", RING, REGS, ms, ms * 1e6 / REGS);
        const void *k = g_store[0]; const ua_reg_cell *u = nvn_hm_get(&g_ua_reg, &k);
        CHECK(u && u->n >= RING / 3 - 1 && u->n <= RING / 3 + 1, "each texture holds a third of the ring");
        CHECK(ms < 2000, "400,000 registrations over cells of thousands of IDs take well under 2 s");
    }

    printf("t_reg_index: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
