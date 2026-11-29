// Programs as bound (nvn_owner.m): the submit's snapshot reads a recorded bind's program from the copy taken when the game bound it, not from the game's memory, which the game
// may have given back before the submission (Xenoblade Chronicles 2, Nintendo Switch 2 Edition: Torna's start stopped the host with SIGBUS). A released program's copy stays
// pinned for the keep, and no longer; a bind whose copy is gone reads the memory where it lies, or is dropped when that is gone too.
// CPU only: no Metal device is needed, so CI runs it.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

// A program in a page of its own, as a game keeps one in memory it may give back: the page is gone with page_gone. The pages come in order from one reservation, so no page
// takes the address of another's while the test runs (the system hands a released page's address out again, and the table may still keep that address's copy)
enum { ARENA = 1u << 20 };
static size_t PAGE;   // the system's page: memory is given back a page at a time, and a program is placed at a page's start
static uint8_t *g_pages, *g_pages_next;
static void *map(size_t n) { void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (p == MAP_FAILED) { perror("mmap"); exit(2); } return p; }
static void prog_set(prog_t *p, NvProg *object) {   // a program as nvnProgramSetShaders leaves it
    memset(p, 0, sizeof *p); p->magic = MAGIC('P', 'R', 'O', 'G'); p->nstage = 1; p->serial = nvn_new_serial();
    serial_put(p->serial, object);
}
static prog_t *page_prog(NvProg *object) {
    if (!g_pages) g_pages = g_pages_next = map(ARENA);
    prog_t *p = (prog_t *)g_pages_next; g_pages_next += PAGE;
    prog_set(p, object);
    return p;
}
static void page_gone(prog_t *p) { if (munmap(p, PAGE)) { perror("munmap"); exit(2); } }
static void release(const prog_t *p) { pthread_mutex_lock(&g_sub_mu); mtl_prog_release((prog_t *)p); pthread_mutex_unlock(&g_sub_mu); }   // nvnProgramFinalize's
static void commit(void) { pthread_mutex_lock(&g_sub_mu); own_prog_held_commit(); pthread_mutex_unlock(&g_sub_mu); }                            // mtl_sub_commit's

int main(void) { @autoreleasepool {
    PAGE = (size_t)sysconf(_SC_PAGESIZE);
    uint64_t keep = g_prog_held_keep_ns;
    prog_t held; const prog_t *src;

    // 1. Bound, then its page is gone before the submission: the snapshot reads the copy, whole
    NvProg *a = [NvProg new]; prog_t *pa = page_prog(a); prog_t as_bound = *pa; uint64_t addr_a = (uint64_t)(uintptr_t)pa;
    own_prog_note(pa);
    page_gone(pa);
    memset(&held, 0xaa, sizeof held); src = nq_prog_source(addr_a, &held);
    CHECK(src == &held && held.serial == as_bound.serial && held.magic == MAGIC('P', 'R', 'O', 'G') && held.nstage == 1, "a bound program is read from its copy once its memory is gone");
    prog_t pinned; mtl_prog_snapshot_pin(&pinned, src);
    CHECK(pinned.serial == as_bound.serial, "the copy takes the serial's pin as the game's memory did");
    prog_t resolved; mtl_prog_snapshot(&resolved, src);
    CHECK(prog_get(&resolved) == a, "a snapshot of the copy resolves the program's object");

    // 2. Released after the bind, its page gone: the serial stays resolvable for a bind not submitted yet, for the keep
    NvProg *b = [NvProg new]; prog_t *pb = page_prog(b); uint64_t serial_b = pb->serial, addr_b = (uint64_t)(uintptr_t)pb;
    own_prog_note(pb); release(pb);
    CHECK(serial_get(serial_b) != nil, "a released program that was bound stays resolvable");
    page_gone(pb);
    src = nq_prog_source(addr_b, &held);
    CHECK(src == &held && held.serial == serial_b && serial_get(held.serial) == b, "a released program's bind reads its copy, and its object still resolves");
    commit();
    CHECK(serial_get(serial_b) != nil, "within the keep the copy keeps its pin");
    g_prog_held_keep_ns = 0;   // the copy was pinned before now: past a keep of zero
    commit();
    CHECK(serial_get(serial_b) == nil, "past the keep a released program's copy loses its pin at the commit");
    g_prog_held_keep_ns = keep;

    // 3. A program released that was never bound: nothing is kept for it
    NvProg *c = [NvProg new]; prog_t *pc = page_prog(c); uint64_t serial_c = pc->serial;
    release(pc);
    CHECK(serial_get(serial_c) == nil, "a released program that was never bound goes as before");
    page_gone(pc);

    // 4. The same address bound again with another program: the copy is the one bound last
    NvProg *d = [NvProg new]; prog_t *pd = page_prog(d);
    own_prog_note(pd); uint64_t first = pd->serial;
    prog_set(pd, d); uint64_t last = pd->serial; own_prog_note(pd);
    page_gone(pd);
    src = nq_prog_source((uint64_t)(uintptr_t)pd, &held);
    CHECK(src == &held && held.serial == last && held.serial != first, "a bind after the program changed reads what was bound last");

    // 5. No copy kept: the program is read where it lies while it can be, and the bind is dropped, not a fault, once it cannot
    NvProg *e = [NvProg new]; prog_t *pe = page_prog(e); uint64_t addr_e = (uint64_t)(uintptr_t)pe;
    src = nq_prog_source(addr_e, &held);
    CHECK(src == &held && held.serial == pe->serial, "without a copy the program is read from the game's memory");
    page_gone(pe);
    CHECK(nq_prog_source(addr_e, &held) == NULL, "a program whose memory is gone and was never copied is dropped");
    CHECK(nq_prog_source(0, &held) == NULL, "no program: nothing to read");

    // 6. Another address in a kept program's slot: the later bind takes the slot, and the pin of the released program it held goes at the commit
    size_t span = 512u << 20; uint8_t *room = map(span);
    NvProg *fa = [NvProg new], *fb = [NvProg new];
    prog_t *sa = (prog_t *)room; prog_set(sa, fa); uint64_t serial_sa = sa->serial, addr_sa = (uint64_t)(uintptr_t)sa;
    own_prog_note(sa); release(sa);
    CHECK(serial_get(serial_sa) != nil, "the first of the slot is kept while released");
    prog_t *sb = NULL;
    for (size_t off = PAGE; off < span; off += PAGE) {   // bind a program at each page until one lands in the first one's slot
        prog_t *cand = (prog_t *)(room + off); prog_set(cand, fb); own_prog_note(cand);
        if (!own_prog_recall(addr_sa, &held)) { sb = cand; break; }
    }
    CHECK(sb != NULL, "a second address lands in the first one's slot");
    if (sb) {
        uint64_t serial_sb = sb->serial, addr_sb = (uint64_t)(uintptr_t)sb;
        CHECK(serial_get(serial_sa) != nil, "the pin of the program the slot no longer keeps waits for the commit");
        commit();
        CHECK(serial_get(serial_sa) == nil, "and goes at the commit");
        src = nq_prog_source(addr_sb, &held);
        CHECK(src == &held && held.serial == serial_sb, "the slot keeps the program bound last");
    }

    printf("t_prog_held: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
